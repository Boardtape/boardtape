# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Local import (PRD-0001 IMP-1 to IMP-5, ING-15; work package 6.7).

The detector's scan, a file's identifier, the import root a folder is in, the
dry-run report, the import job through to a published file, and the Ingest
routes. Everything runs in temporary folders on this machine, with synthetic
``.m4a`` files; nothing uses the network.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from pipeline_harness import (
    PLUGINS,
    World,
    clear,
    library_files,
    make_instances,
    make_worker,
    make_world,
    reopen,
    wait_for,
    wait_for_job,
)
from sqlalchemy import Table, delete, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.authorize import Actor, Via
from boardtape.builtin.storage_local.detect import scan_import_dir
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.db.models import (
    Job,
    JobStatus,
    Performance,
    PerformanceState,
    Recording,
    Role,
    User,
)
from boardtape.pipeline.core import IMPORT_FILE, PROBE
from boardtape.pipeline.import_dir import (
    ImportRootInvalid,
    SkipReason,
    identifier_of,
    queue_import,
    resolve_directory,
    scan,
)
from boardtape.pipeline.trash import RESTORE, TRASH
from boardtape.plugins.instances import PluginInstances
from boardtape.storage.atomic import UnsafePathError
from boardtape_sdk.testing import synthetic_m4a

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")

CHANNEL = "Synthetic Channel"
CLOSING = "Synthetic Artist - Closing Set [SyntheticI1].m4a"
SUNRISE = "Sunrise Session [SyntheticI2].m4a"


def write_m4a(path: Path, duration_ms: int = 6000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(synthetic_m4a(duration_ms))
    return path


@pytest.fixture
def imports(tmp_path: Path) -> Path:
    """An import root: two importable files, and one of each kind that is skipped."""
    root = tmp_path / "import"
    write_m4a(root / CHANNEL / CLOSING)
    write_m4a(root / SUNRISE, 4000)
    (root / "notes.txt").write_text("synthetic notes\n")
    write_m4a(root / "Untitled Mix.m4a")
    write_m4a(root / "Back to Back [SyntheticA1] [SyntheticA2].m4a")
    write_m4a(root / "One" / "Twice [SyntheticD1].m4a")
    write_m4a(root / "Two" / "Twice [SyntheticD1].m4a")
    write_m4a(root / ".Hidden [SyntheticH1].m4a")
    write_m4a(root / CHANNEL / "Deeper" / "Too Deep [SyntheticT1].m4a")
    return root


# ---------------------------------------------------------------- the name


@pytest.mark.parametrize(
    ("name", "source_id", "reason"),
    [
        (CLOSING, "SyntheticI1", None),
        ("Set [Part 1] [SyntheticI1].m4a", "SyntheticI1", None),
        ("notes.txt", None, SkipReason.UNSUPPORTED_TYPE),
        ("Set [SyntheticI1].mp3", None, SkipReason.UNSUPPORTED_TYPE),
        ("Untitled Mix.m4a", None, SkipReason.NO_IDENTIFIER),
        ("Set [SyntheticI1] remastered.m4a", None, SkipReason.NO_IDENTIFIER),
        ("Set [too-short].m4a", None, SkipReason.NO_IDENTIFIER),
        ("Set [SyntheticA1] [SyntheticA2].m4a", None, SkipReason.AMBIGUOUS_IDENTIFIER),
    ],
)
def test_the_identifier_is_the_last_bracketed_group(
    name: str, source_id: str | None, reason: SkipReason | None
):
    assert identifier_of(name) == (source_id, reason)


# ---------------------------------------------------------------- the root


def test_a_folder_is_resolved_inside_its_root(imports: Path):
    assert resolve_directory([imports], imports) == (imports, PurePosixPath("."))
    assert resolve_directory([imports], imports / CHANNEL) == (imports, PurePosixPath(CHANNEL))


def test_the_innermost_root_wins(imports: Path):
    inner = imports / CHANNEL
    assert resolve_directory([imports, inner], inner) == (inner, PurePosixPath("."))


def test_a_relative_folder_is_read_from_the_working_directory(
    imports: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(imports)
    assert resolve_directory([imports], Path(CHANNEL)) == (imports, PurePosixPath(CHANNEL))


@pytest.mark.parametrize("where", ["outside", "parent", "dotdot"])
def test_a_folder_outside_every_root_is_refused(imports: Path, tmp_path: Path, where: str):
    directory = {
        "outside": tmp_path / "elsewhere",
        "parent": tmp_path,
        "dotdot": imports / CHANNEL / ".." / "..",
    }[where]
    with pytest.raises(ImportRootInvalid, match="not inside an import root"):
        resolve_directory([imports], directory)


def test_no_root_set_up_says_which_setting(imports: Path):
    with pytest.raises(ImportRootInvalid) as caught:
        resolve_directory([], imports)
    assert "imports.roots" in (caught.value.hint or "")


def test_a_symlinked_root_can_be_named_by_its_target(imports: Path, tmp_path: Path):
    link = tmp_path / "import-link"
    link.symlink_to(imports, target_is_directory=True)
    assert resolve_directory([link], imports / CHANNEL) == (link, PurePosixPath(CHANNEL))


# ---------------------------------------------------------------- the scan


def test_the_scan_finds_regular_files_one_level_down(imports: Path):
    found = [str(f.path) for f in scan_import_dir(imports)]
    assert f"{CHANNEL}/{CLOSING}" in found
    assert SUNRISE in found and "notes.txt" in found
    assert not any("Hidden" in path or "Too Deep" in path for path in found)


def test_the_scan_skips_links_and_special_files(imports: Path, tmp_path: Path):
    outside = write_m4a(tmp_path / "outside" / "Leak [SyntheticL1].m4a")
    (imports / "Leak [SyntheticL1].m4a").symlink_to(outside)
    (imports / "Linked Channel").symlink_to(outside.parent, target_is_directory=True)
    os.mkfifo(imports / "Pipe [SyntheticP1].m4a")
    found = [str(f.path) for f in scan_import_dir(imports)]
    assert not any("Leak" in path or "Pipe" in path for path in found)


def test_a_folder_reached_through_a_link_is_refused(imports: Path, tmp_path: Path):
    outside = write_m4a(tmp_path / "outside" / "Leak [SyntheticL1].m4a")
    (imports / "Linked Channel").symlink_to(outside.parent, target_is_directory=True)
    with pytest.raises(UnsafePathError):
        scan_import_dir(imports, "Linked Channel")


def test_the_scan_of_a_folder_names_files_from_the_root(imports: Path):
    found = [str(f.path) for f in scan_import_dir(imports, CHANNEL)]
    assert found == [f"{CHANNEL}/Deeper/Too Deep [SyntheticT1].m4a", f"{CHANNEL}/{CLOSING}"]


# ---------------------------------------------------------------- the database


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "sqlite":
        return f"sqlite+aiosqlite:///{tmp_path / 'import.db'}"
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
async def world(
    engine: AsyncEngine, instances: PluginInstances, tmp_path: Path, imports: Path
) -> World:
    return await make_world(
        engine, instances, tmp_path / "library", tmp_path / "work", import_roots=[imports]
    )


async def _counts(engine: AsyncEngine) -> tuple[int, int]:
    async with AsyncSession(engine) as db:
        performances = len((await db.scalars(select(Performance.id))).all())
        jobs = len((await db.scalars(select(Job.id))).all())
    return performances, jobs


def _reasons(report: Any) -> dict[str, SkipReason]:
    return {s.path: s.reason for s in report.skipped}


async def test_the_dry_run_reports_every_file_and_changes_nothing(world: World, imports: Path):
    report = await scan(world.engine, world.library_id, imports)
    assert [(a.path, a.source_id, a.title, a.performer) for a in report.accepted] == [
        (SUNRISE, "SyntheticI2", "Sunrise Session", None),
        (f"{CHANNEL}/{CLOSING}", "SyntheticI1", "Synthetic Artist - Closing Set", CHANNEL),
    ]
    assert _reasons(report) == {
        "Back to Back [SyntheticA1] [SyntheticA2].m4a": SkipReason.AMBIGUOUS_IDENTIFIER,
        "One/Twice [SyntheticD1].m4a": SkipReason.AMBIGUOUS_IDENTIFIER,
        "Two/Twice [SyntheticD1].m4a": SkipReason.AMBIGUOUS_IDENTIFIER,
        "Untitled Mix.m4a": SkipReason.NO_IDENTIFIER,
        "notes.txt": SkipReason.UNSUPPORTED_TYPE,
    }
    assert all(s.message for s in report.skipped)
    assert await _counts(world.engine) == (0, 0)


@pytest.mark.ffmpeg
async def test_an_imported_file_is_published_and_the_original_kept(world: World, imports: Path):
    original = imports / CHANNEL / CLOSING
    before = (original.read_bytes(), original.stat().st_mtime_ns, original.stat().st_ino)
    result = await queue_import(world.engine, world.backend, world.library_id, imports)
    assert [q.path for q in result.queued] == [SUNRISE, f"{CHANNEL}/{CLOSING}"]
    assert result.failed == ()
    async with running(world):
        for queued in result.queued:
            await wait_for(world.engine, queued.performance_id, PerformanceState.PUBLISHED)
    closing = result.queued[1].performance_id
    async with AsyncSession(world.engine) as db:
        performance = await db.get(Performance, closing)
        recording = await db.scalar(select(Recording).where(Recording.performance_id == closing))
    assert performance is not None and recording is not None
    assert (performance.title, performance.performer) == ("Synthetic Artist - Closing Set", CHANNEL)
    assert (recording.origin, recording.source, recording.external_id) == (
        "import",
        "youtube",
        "SyntheticI1",
    )
    assert recording.import_path == f"{CHANNEL}/{CLOSING}"
    assert recording.source_url == "https://www.youtube.com/watch?v=SyntheticI1"
    published = library_files(world.root)
    assert any(key.endswith("Synthetic Artist - Closing Set.m4a") for key in published)
    assert any("Sunrise Session" in key for key in published)
    # IMP-3: the original is only read.
    assert (original.read_bytes(), original.stat().st_mtime_ns, original.stat().st_ino) == before


async def test_importing_twice_queues_nothing_the_second_time(world: World, imports: Path):
    first = await queue_import(world.engine, world.backend, world.library_id, imports)
    assert len(first.queued) == 2
    counts = await _counts(world.engine)
    second = await queue_import(world.engine, world.backend, world.library_id, imports)
    assert second.queued == () and second.failed == ()
    assert second.report.accepted == ()
    reasons = _reasons(second.report)
    assert reasons[f"{CHANNEL}/{CLOSING}"] == SkipReason.QUEUED
    assert reasons[SUNRISE] == SkipReason.QUEUED
    assert {s.performance_id for s in second.report.skipped if s.reason == SkipReason.QUEUED} == {
        q.performance_id for q in first.queued
    }
    assert await _counts(world.engine) == counts


async def test_a_source_item_in_the_library_is_skipped(world: World, imports: Path):
    first = await queue_import(world.engine, world.backend, world.library_id, imports)
    async with AsyncSession(world.engine) as db:
        for job in (await db.scalars(select(Job))).all():
            job.status = JobStatus.SUCCEEDED
        await db.commit()
    report = await scan(world.engine, world.library_id, imports)
    assert _reasons(report)[SUNRISE] == SkipReason.IN_LIBRARY
    assert {s.performance_id for s in report.skipped if s.path == SUNRISE} == {
        first.queued[0].performance_id
    }


async def test_a_recording_whose_job_was_never_queued_is_imported_again(
    world: World, imports: Path
):
    first = await queue_import(world.engine, world.backend, world.library_id, imports)
    async with AsyncSession(world.engine) as db:
        await db.execute(delete(Job))
        await db.commit()
    again = await queue_import(world.engine, world.backend, world.library_id, imports)
    assert [q.performance_id for q in again.queued] == [q.performance_id for q in first.queued]


async def _failed_import(world: World, performance_id: int) -> Job:
    async with running(world):
        await wait_for(world.engine, performance_id, PerformanceState.NEEDS_ATTENTION)
    (job,) = await wait_for_job(world.engine, IMPORT_FILE, JobStatus.FAILED, count=None)
    async with AsyncSession(world.engine) as db:
        assert (await db.scalars(select(Job).where(Job.kind == PROBE))).first() is None
    return job


@asynccontextmanager
async def running(world: World) -> AsyncIterator[None]:
    worker = make_worker(world)
    await worker.start()
    try:
        yield
    finally:
        await worker.stop(dt.timedelta(seconds=5))


def _only(world: World, imports: Path) -> None:
    """Leave one importable file in the root: the closing set."""
    os.unlink(imports / SUNRISE)


async def test_a_file_replaced_after_the_scan_is_refused(world: World, imports: Path):
    _only(world, imports)
    result = await queue_import(world.engine, world.backend, world.library_id, imports)
    path = imports / CHANNEL / CLOSING
    replacement = write_m4a(path.with_name("replacement.tmp"), 2000)
    os.replace(replacement, path)  # IMP-4: another file under the scanned name
    job = await _failed_import(world, result.queued[0].performance_id)
    assert job.error is not None and job.error["code"] == "import.file_changed"
    assert library_files(world.root) == {}


async def test_a_file_swapped_for_a_link_is_refused_and_never_followed(
    world: World, imports: Path, tmp_path: Path
):
    _only(world, imports)
    result = await queue_import(world.engine, world.backend, world.library_id, imports)
    path = imports / CHANNEL / CLOSING
    secret = tmp_path / "data" / "secret.m4a"
    write_m4a(secret)
    path.unlink()
    path.symlink_to(secret)
    job = await _failed_import(world, result.queued[0].performance_id)
    assert job.error is not None and job.error["code"] == "import.file_changed"
    assert not any(world.work_dir.rglob("audio.*"))


async def test_a_folder_swapped_for_a_link_is_refused(world: World, imports: Path, tmp_path: Path):
    _only(world, imports)
    result = await queue_import(world.engine, world.backend, world.library_id, imports)
    elsewhere = tmp_path / "elsewhere"
    shutil.move(imports / CHANNEL, elsewhere)
    (imports / CHANNEL).symlink_to(elsewhere, target_is_directory=True)
    job = await _failed_import(world, result.queued[0].performance_id)
    assert job.error is not None and job.error["code"] == "import.file_changed"


async def test_a_root_no_longer_configured_is_refused(
    world: World, imports: Path, instances: PluginInstances
):
    _only(world, imports)
    result = await queue_import(world.engine, world.backend, world.library_id, imports)
    without = reopen(
        world.engine, instances, world.root, world.work_dir,
        world.library_id, world.source_instance_id, world.storage_instance_id,
    )  # fmt: skip
    job = await _failed_import(without, result.queued[0].performance_id)
    assert job.error is not None and job.error["code"] == "import.root_invalid"


# ---------------------------------------------------------------- the routes


class ActorSource:
    def __init__(self, actor: Actor) -> None:
        self.actor = actor

    async def __call__(self, request: Request, db: AsyncSession) -> Actor | None:
        return self.actor


@pytest.fixture
async def actor(engine: AsyncEngine) -> Actor:
    users = cast(Table, User.__table__)
    async with engine.begin() as conn:
        await conn.execute(delete(users).where(users.c.username == "synthetic-importer"))
        user_id = (
            await conn.execute(
                insert(users)
                .values(username="synthetic-importer", role=Role.ADMIN)
                .returning(users.c.id)
            )
        ).scalar_one()
    return Actor(user_id=user_id, role=Role.ADMIN, via=Via.SESSION, credential_id=7)


@pytest.fixture
async def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, world: World, actor: Actor
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    app: FastAPI = create_app(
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
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


async def test_the_roots_route_lists_the_configured_roots(client: httpx.AsyncClient, imports: Path):
    answer = await client.get("/api/v1/ingest/import-roots")
    assert answer.status_code == 200
    assert answer.json() == {"roots": [{"path": str(imports)}], "hint": None}


async def test_the_scan_route_is_the_dry_run(
    client: httpx.AsyncClient, world: World, imports: Path
):
    answer = await client.post(
        f"/api/v1/libraries/{world.library_id}/ingest/imports/scan",
        json={"root": str(imports), "directory": CHANNEL},
    )
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["directory"] == CHANNEL
    assert [a["path"] for a in body["accepted"]] == [
        f"{CHANNEL}/Deeper/Too Deep [SyntheticT1].m4a",
        f"{CHANNEL}/{CLOSING}",
    ]
    assert body["skipped"] == []
    assert await _counts(world.engine) == (0, 0)


async def test_the_import_route_queues_once(client: httpx.AsyncClient, world: World, imports: Path):
    path = f"/api/v1/libraries/{world.library_id}/ingest/imports"
    first = await client.post(path, json={"root": str(imports)})
    assert first.status_code == 200, first.text
    queued = first.json()["queued"]
    assert [q["job"]["kind"] for q in queued] == [IMPORT_FILE, IMPORT_FILE]
    second = await client.post(path, json={"root": str(imports)})
    assert second.status_code == 200
    assert second.json()["queued"] == []
    assert {s["reason"] for s in second.json()["report"]["skipped"]} >= {"queued"}


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"root": "/nowhere/synthetic"}, "root"),
        ({"root": "IMPORTS", "directory": "../.."}, "directory"),
        ({"root": "IMPORTS", "directory": "Missing Folder"}, "directory"),
    ],
)
async def test_a_root_or_folder_outside_the_roots_is_refused(
    client: httpx.AsyncClient, world: World, imports: Path, body: dict[str, str], field: str
):
    body = {k: (str(imports) if v == "IMPORTS" else v) for k, v in body.items()}
    answer = await client.post(
        f"/api/v1/libraries/{world.library_id}/ingest/imports/scan", json=body
    )
    assert answer.status_code == 422, answer.text
    assert answer.json()["code"] == "import.root_invalid"
    assert [f["field"] for f in answer.json()["fields"]] == [field]


async def test_an_unknown_library_is_not_found(client: httpx.AsyncClient, imports: Path):
    answer = await client.post(
        "/api/v1/libraries/999999/ingest/imports/scan", json={"root": str(imports)}
    )
    assert answer.status_code == 404


@pytest.mark.ffmpeg
async def test_a_delete_cancels_a_waiting_import_and_a_restore_offers_it_again(
    client: httpx.AsyncClient, world: World, imports: Path
):
    """A delete stops the import as it stops the chain (6.6, REC-7), and a restore needs attention.

    Nothing is copied or queued for a deleted performance. Restored, the
    cancelled import holds it (PIPE-1), and retrying that job imports it.
    """
    _only(world, imports)
    (queued,) = (await queue_import(world.engine, world.backend, world.library_id, imports)).queued
    performance_id = queued.performance_id
    deleted = await client.delete(f"/api/v1/performances/{performance_id}")
    assert deleted.status_code == 202, deleted.text
    import_job = await world.backend.get(queued.job_id)
    assert import_job is not None and import_job.status == JobStatus.CANCELLED

    async with running(world):
        await wait_for_job(world.engine, TRASH, JobStatus.SUCCEEDED)
    async with AsyncSession(world.engine) as db:
        kinds = set(await db.scalars(select(Job.kind).where(Job.performance_id == performance_id)))
        recording = (
            await db.scalars(select(Recording).where(Recording.performance_id == performance_id))
        ).one()
    assert kinds == {IMPORT_FILE, TRASH}
    assert recording.working_copy is None

    restored = await client.post(f"/api/v1/performances/{performance_id}/restore")
    assert restored.status_code == 202, restored.text
    async with running(world):
        (restore,) = await wait_for_job(world.engine, RESTORE, JobStatus.SUCCEEDED)
    assert restore.result is not None and restore.result["state"] == "needs_attention"
    page = (await client.get(f"/api/v1/performances/{performance_id}")).json()
    assert page["state"] == "needs_attention"
    assert page["attention"]["kind"] == IMPORT_FILE

    retried = await client.post(f"/api/v1/jobs/{queued.job_id}/retry")
    assert retried.status_code == 200, retried.text
    async with running(world):
        await wait_for(world.engine, performance_id, PerformanceState.PUBLISHED)
    assert (imports / CHANNEL / CLOSING).exists()
