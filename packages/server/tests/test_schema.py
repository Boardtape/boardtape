# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Schema 0001: the tables, the scoping rules and the constraints, as migrated.

Every test runs against a database that the migrations created, up to head
(not ``metadata.create_all``), on SQLite and, with ``BOARDTAPE_TEST_DATABASE_URL``,
on PostgreSQL. All data is synthetic.
"""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from alembic.script import ScriptDirectory
from sqlalchemy import delete, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate, models
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Base,
    Delivery,
    FileStatus,
    Job,
    Library,
    Performance,
    PluginInstance,
    Publication,
    PublicationFile,
    Recording,
    Tracklist,
    User,
)
from boardtape.errors import BoardtapeError, error_fields

HEAD = ScriptDirectory.from_config(migrate.alembic_config()).get_current_head()

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")

#: The tables plan work package 1.4 lists: ADR-0003's, ADR-0002's, then the rest.
PLANNED_TABLES = {
    *("users", "libraries", "library_members", "invitations", "api_keys", "audit_log"),
    *("jobs", "schedules"),
    *("sessions", "plugin_instances", "secrets", "subscriptions", "performances"),
    *("recordings", "tracklists", "publications", "publication_files", "job_logs"),
    "deliveries",
}
#: Beyond the plan's list: a library's player targets (LIB-1), and the items a
#: subscription has seen (ADR-0031, revision 0013).
EXTRA_TABLES = {"player_targets", "subscription_seen_items"}

#: Rows that belong to a library (ADR-0003). ``jobs``, ``job_logs``,
#: ``schedules`` and ``audit_log`` may be about no library, so theirs is nullable.
LIBRARY_SCOPED = {
    *("library_members", "invitations", "player_targets", "subscriptions", "performances"),
    *("recordings", "tracklists", "publications", "publication_files", "deliveries"),
    *("jobs", "job_logs", "schedules", "audit_log"),
    "subscription_seen_items",
}
NULLABLE_LIBRARY = {"jobs", "job_logs", "schedules", "audit_log"}

#: Rows a person's action creates (ADR-0003). Sessions and API keys belong to
#: ``user_id``; audit entries name their actor; the rest are made by jobs.
CREATED_BY = {
    *("users", "libraries", "library_members", "invitations", "api_keys", "plugin_instances"),
    *("secrets", "player_targets", "jobs", "schedules", "subscriptions", "performances"),
    *("recordings", "tracklists"),
}

#: PostgreSQL truncates longer identifiers, which autogenerate then sees as drift.
MAX_IDENTIFIER = 63


def _backends() -> list[Any]:
    pg = pytest.mark.skipif(not PG_URL.startswith("postgresql"), reason="no Postgres test database")
    return [pytest.param("sqlite", id="sqlite"), pytest.param("postgres", id="postgres", marks=pg)]


@pytest.fixture(params=_backends())
async def engine(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    """An app engine (foreign keys on) on a database the migrations created, up to head."""
    if request.param == "sqlite":
        url = f"sqlite+aiosqlite:///{tmp_path / 'boardtape.db'}"
    else:
        url = PG_URL
    settings = Settings(data_dir=tmp_path, database=DatabaseSettings(url=url))
    if request.param == "postgres":
        await migrate.reset_async(url)
    assert await migrate.upgrade_async(settings.database_url) == HEAD
    eng = create_engine(settings.database_url)
    try:
        yield eng
    finally:
        await eng.dispose()
        if request.param == "postgres":
            await migrate.reset_async(url)


@pytest.fixture
def session(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def _inspect(engine: AsyncEngine, what):
    async with engine.connect() as conn:
        return await conn.run_sync(lambda sync: what(inspect(sync)))


async def _library(sessions: async_sessionmaker[AsyncSession], name: str = "Library A") -> Library:
    async with sessions() as s:
        admin = User(username=f"admin-{name}", password_hash="$argon2id$synthetic")
        s.add(admin)
        await s.flush()
        storage = PluginInstance(kind="storage", plugin="local", name=f"store-{name}")
        s.add(storage)
        await s.flush()
        library = Library(name=name, storage_instance_id=storage.id, created_by=admin.id)
        s.add(library)
        await s.commit()
        return library


async def _performance(
    sessions: async_sessionmaker[AsyncSession], library: Library, external_id: str = "BTsyn00001"
) -> tuple[Performance, Recording]:
    async with sessions() as s:
        performance = Performance(library_id=library.id, title="Synthetic Set", performer="DJ Test")
        s.add(performance)
        await s.flush()
        recording = Recording(
            library_id=library.id,
            performance_id=performance.id,
            origin="download",
            source="fake",
            source_kind="item",
            external_id=external_id,
        )
        s.add(recording)
        await s.commit()
        return performance, recording


# ---------------------------------------------------------------- shape


async def test_every_planned_table_exists(engine: AsyncEngine):
    tables = set(await _inspect(engine, lambda i: i.get_table_names()))
    assert tables == PLANNED_TABLES | EXTRA_TABLES | {"alembic_version"}
    assert set(Base.metadata.tables) == PLANNED_TABLES | EXTRA_TABLES


async def test_library_scoped_rows_carry_library_id(engine: AsyncEngine):
    def columns(i) -> dict[str, dict[str, bool]]:
        return {
            t: {c["name"]: c["nullable"] for c in i.get_columns(t)} for t in i.get_table_names()
        }

    def references(i) -> dict[str, set[str]]:
        return {
            t: {fk["referred_table"] for fk in i.get_foreign_keys(t)} for t in i.get_table_names()
        }

    cols = await _inspect(engine, columns)
    refs = await _inspect(engine, references)
    for table in LIBRARY_SCOPED:
        assert "library_id" in cols[table], table
        assert cols[table]["library_id"] is (table in NULLABLE_LIBRARY), table
        assert "libraries" in refs[table], table
    # A row that points at a library-scoped row belongs to that library too.
    for table, referred in refs.items():
        if referred & (LIBRARY_SCOPED | {"libraries"}) and table != "libraries":
            assert table in LIBRARY_SCOPED, table


async def test_user_created_rows_carry_created_by(engine: AsyncEngine):
    def created_by(i) -> dict[str, tuple[bool, str | None] | None]:
        out: dict[str, tuple[bool, str | None] | None] = {}
        for t in i.get_table_names():
            col = next((c for c in i.get_columns(t) if c["name"] == "created_by"), None)
            fk = next(
                (fk for fk in i.get_foreign_keys(t) if fk["constrained_columns"] == ["created_by"]),
                None,
            )
            out[t] = None if col is None else (col["nullable"], fk and fk["referred_table"])
        return out

    found = await _inspect(engine, created_by)
    assert {t for t, v in found.items() if v is not None} == CREATED_BY
    for table in CREATED_BY:
        assert found[table] == (True, "users"), table


def test_constraint_and_index_names_fit_postgres():
    for table in Base.metadata.tables.values():
        for item in (*table.constraints, *table.indexes):
            assert item.name and len(str(item.name)) <= MAX_IDENTIFIER, item.name


def test_the_migrations_import_nothing_from_boardtape():
    """Migrations must not import the application (docs/database.md)."""
    revisions = sorted(Path(migrate.SCRIPT_LOCATION, "versions").glob("[0-9][0-9][0-9][0-9]_*.py"))
    assert len(revisions) >= 2
    for revision in revisions:
        source = revision.read_text(encoding="utf-8")
        assert "import boardtape" not in source and "from boardtape" not in source, revision


def test_known_values_are_open_strings():
    """No CHECK pins a stored value (ADR-0007): the only CHECKs say that one of two columns
    is set, a user's identity and a delivery's player."""
    checks = [
        str(c.name)
        for t in Base.metadata.tables.values()
        for c in t.constraints
        if c.__class__.__name__ == "CheckConstraint"
    ]
    assert sorted(checks) == ["ck_deliveries_player_known", "ck_users_identified"]
    assert models.PerformanceState.NEEDS_ATTENTION == "needs_attention"


# ---------------------------------------------------------------- users (ADR-0023 decision 15)


async def test_home_assistant_user_id_is_nullable_and_unique(session):
    async with session() as s:
        s.add_all([User(username="admin"), User(username="second")])  # neither linked
        s.add(User(home_assistant_user_id="0" * 32, display_name="Synthetic Person"))
        await s.commit()
    async with session() as s:
        linked = (await s.scalars(select(User).where(User.username.is_(None)))).one()
        assert linked.password_hash is None and linked.role == models.Role.ADMIN
        s.add(User(home_assistant_user_id="0" * 32))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_a_user_has_a_username_or_a_home_assistant_id(session):
    async with session() as s:
        s.add(User(display_name="Nobody"))
        with pytest.raises(IntegrityError):
            await s.commit()


# ---------------------------------------------------------------- the archive


async def test_same_source_item_is_in_a_library_once(session):
    """PIPE-3: the second add finds the first recording instead of making another."""
    library = await _library(session)
    other = await _library(session, "Library B")
    await _performance(session, library)
    await _performance(session, other)  # another library may hold it too
    with pytest.raises(IntegrityError):
        await _performance(session, library)


async def test_one_active_tracklist_per_performance(session):
    """SET-1: several tracklists, at most one active (the pipeline keeps exactly one)."""
    library = await _library(session)
    performance, recording = await _performance(session, library)

    def tracklist(active: bool, provider: str) -> Tracklist:
        return Tracklist(
            library_id=library.id,
            performance_id=performance.id,
            recording_id=recording.id,
            provider=provider,
            origin=models.TracklistOrigin.IMPORT,
            is_active=active,
            row_count=2,
            timed=True,
            candidate={"provider": provider, "entries": []},
        )

    async with session() as s:
        s.add_all([tracklist(True, "manual"), tracklist(False, "fake_chapters")])
        await s.commit()
    async with session() as s:
        s.add(tracklist(True, "other"))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_two_files_never_share_a_path_in_a_library(session):
    """PUB-7 and PUB-9: keys that differ only by case are the same path."""
    library = await _library(session)
    first, _ = await _performance(session, library, "BTsyn00001")
    second, _ = await _performance(session, library, "BTsyn00002")

    def file(publication: Publication, key: str) -> PublicationFile:
        return PublicationFile(
            library_id=library.id,
            publication_id=publication.id,
            rendition="audio",
            key=key,
            key_folded=key.casefold(),
            content_hash="sha256:" + "0" * 64,
            size=1,
        )

    async with session() as s:
        pubs = [Publication(library_id=library.id, performance_id=p.id) for p in (first, second)]
        s.add_all(pubs)
        await s.flush()
        s.add(file(pubs[0], "DJ Test/Set.m4a"))
        await s.commit()
    async with session() as s:
        s.add(file(pubs[1], "dj test/set.M4A"))
        with pytest.raises(IntegrityError):
            await s.commit()


async def test_a_trashed_file_holds_no_path(session):
    """REC-7 and the preference on #81: a deleted performance never blocks a new one."""
    library = await _library(session)
    first, _ = await _performance(session, library, "BTsyn00001")
    second, _ = await _performance(session, library, "BTsyn00002")

    def file(publication: Publication, key: str, status: str) -> PublicationFile:
        return PublicationFile(
            library_id=library.id,
            publication_id=publication.id,
            rendition="audio",
            key=key,
            key_folded=key.casefold(),
            content_hash="sha256:" + "0" * 64,
            size=1,
            status=status,
            trash_key="opaque" if status == FileStatus.TRASHED else None,
        )

    async with session() as s:
        pubs = [Publication(library_id=library.id, performance_id=p.id) for p in (first, second)]
        s.add_all(pubs)
        await s.flush()
        s.add(file(pubs[0], "DJ Test/Set.m4a", FileStatus.TRASHED))
        s.add(file(pubs[1], "dj test/set.M4A", FileStatus.UNCHECKED))
        await s.commit()
    async with session() as s:  # taking the trashed one out of the trash collides
        trashed = await s.scalar(
            select(PublicationFile).where(PublicationFile.status == FileStatus.TRASHED)
        )
        assert trashed is not None
        trashed.status = FileStatus.UNCHECKED
        with pytest.raises(IntegrityError):
            await s.commit()
    async with session() as s:  # leave no two files at one path behind
        await s.execute(delete(PublicationFile))
        await s.commit()


async def test_purging_a_performance_removes_its_rows_and_keeps_history(session):
    """REC-8's purge: the record goes with its parts; jobs and deliveries stay."""
    library = await _library(session)
    performance, recording = await _performance(session, library)
    async with session() as s:
        player = PluginInstance(kind="player", plugin="webhook", name="hook")
        publication = Publication(library_id=library.id, performance_id=performance.id)
        s.add_all([player, publication])
        await s.flush()
        job = Job(library_id=library.id, kind="publish", performance_id=performance.id)
        s.add(job)
        await s.flush()
        delivery = Delivery(
            library_id=library.id,
            publication_id=publication.id,
            player_instance_id=player.id,
            job_id=job.id,
            event="removed",
            change={"event": "removed", "publication_id": str(publication.id)},
        )
        s.add(delivery)
        await s.commit()
    async with session() as s:
        await s.execute(delete(Performance).where(Performance.id == performance.id))
        await s.commit()
    async with session() as s:
        assert await s.get(Recording, recording.id) is None
        assert await s.get(Publication, publication.id) is None
        kept_job = await s.get(Job, job.id)
        kept_delivery = await s.get(Delivery, delivery.id)
        assert kept_job is not None and kept_job.performance_id is None
        assert kept_delivery is not None and kept_delivery.publication_id is None


async def test_a_library_with_performances_cannot_be_deleted(session):
    library = await _library(session)
    await _performance(session, library)
    async with session() as s:
        with pytest.raises(IntegrityError):
            await s.execute(delete(Library).where(Library.id == library.id))


async def test_a_storage_instance_holds_one_library(session):
    """Its marker file names one library (LIB-3, ADR-0020)."""
    library = await _library(session)
    async with session() as s:
        s.add(Library(name="Library B", storage_instance_id=library.storage_instance_id))
        with pytest.raises(IntegrityError):
            await s.commit()


# ---------------------------------------------------------------- jobs (ADR-0002)


async def test_job_timestamps_are_aware_utc_and_error_is_error_fields(session):
    class SyntheticError(BoardtapeError):
        code = "test.synthetic"
        retryable = True

    async with session() as s:
        job = Job(kind="health_check", error=dict(error_fields(SyntheticError("synthetic"))))
        s.add(job)
        await s.commit()
    async with session() as s:
        stored = await s.get(Job, job.id)
        assert stored is not None
        assert stored.library_id is None and stored.status == models.JobStatus.QUEUED
        assert stored.created_at.tzinfo is dt.UTC and stored.run_after.tzinfo is dt.UTC
        assert stored.error == {
            "code": "test.synthetic",
            "message": "synthetic",
            "hint": None,
            "retryable": True,
        }


async def test_ids_are_never_reused(session):
    """A purged job's id is never given to the next one (SQLite AUTOINCREMENT)."""
    async with session() as s:
        first = Job(kind="probe")
        s.add(first)
        await s.commit()
    async with session() as s:
        await s.execute(delete(Job))
        await s.commit()
    async with session() as s:
        second = Job(kind="probe")
        s.add(second)
        await s.commit()
    assert second.id > first.id
