# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

import asyncio
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import create_engine as create_sync_engine
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine
from boardtape.errors import BoardtapeError

ALEMBIC_DIR = Path(migrate.__file__).with_name("alembic")
REPO_ROOT = Path(__file__).resolve().parents[3]
#: The real head revision.
HEAD = ScriptDirectory.from_config(migrate.alembic_config()).get_current_head()

CASCADE_MIGRATION = '''
"""Parent/child with ON DELETE CASCADE, then a batch rebuild of the parent."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = "0000"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("parent", sa.Column("id", sa.Integer, primary_key=True))
    op.create_table(
        "child",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("parent_id", sa.Integer, sa.ForeignKey("parent.id", ondelete="CASCADE")),
    )
    op.execute("INSERT INTO parent (id) VALUES (1), (2)")
    op.execute("INSERT INTO child (id, parent_id) VALUES (1, 1), (2, 1), (3, 2)")
    # Batch mode copies parent into a new table and DROPs the original: with
    # foreign keys on, that DROP cascades into child.
    with op.batch_alter_table("parent", recreate="always") as batch:
        batch.add_column(sa.Column("name", sa.String(50)))


def downgrade():
    op.drop_table("child")
    op.drop_table("parent")
'''

ORPHAN_MIGRATION = """
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = "0000"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("parent", sa.Column("id", sa.Integer, primary_key=True))
    op.create_table(
        "child",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("parent_id", sa.Integer, sa.ForeignKey("parent.id")),
    )
    op.execute("INSERT INTO child (id, parent_id) VALUES (1, 42)")  # no parent 42


def downgrade():
    op.drop_table("child")
    op.drop_table("parent")
"""

SLOW_MIGRATION = """
import time

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = "0000"
branch_labels = None
depends_on = None


def upgrade():
    # Long enough that a concurrent run reads the revision while this one is
    # still inside its transaction (if nothing serialises them).
    time.sleep(0.5)
    op.create_table("slow", sa.Column("id", sa.Integer, primary_key=True))


def downgrade():
    op.drop_table("slow")
"""


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    db = tmp_path / "data" / "boardtape.db"
    return Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}")
    )


def _sync_url(settings: Settings) -> str:
    return "sqlite:///" + settings.database_url.split(":///", 1)[1]


def _version(settings: Settings) -> str | None:
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.connect() as conn:
            if "alembic_version" not in inspect(conn).get_table_names():
                return None
            return conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
    finally:
        engine.dispose()


def _scalar(settings: Settings, sql: str):
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.connect() as conn:
            return conn.exec_driver_sql(sql).scalar()
    finally:
        engine.dispose()


def _baseline_scripts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the migration environment with only the empty baseline, ``0000``.

    The tests of the migration machinery run their own revisions on it, apart
    from the real schema (``test_schema.py`` covers that).
    """
    scripts = tmp_path / "alembic"
    shutil.copytree(ALEMBIC_DIR, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    for revision in (scripts / "versions").glob("*.py"):
        if not revision.name.startswith("0000_"):
            revision.unlink()
    monkeypatch.setattr(migrate, "SCRIPT_LOCATION", scripts)
    return scripts


@pytest.fixture
def scripts_with(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The baseline alone plus one extra revision, ``0001``."""

    def install(source: str) -> Path:
        scripts = _baseline_scripts(tmp_path, monkeypatch)
        (scripts / "versions" / "0001_test.py").write_text(source, encoding="utf-8")
        monkeypatch.setattr(migrate, "SCRIPT_LOCATION", scripts)
        return scripts

    return install


def test_up_down_up_and_no_drift(settings: Settings):
    assert migrate.upgrade("head", settings) == HEAD
    assert _version(settings) == HEAD
    assert migrate.reset(settings) == "base"
    assert _version(settings) is None
    tables = "SELECT group_concat(name) FROM sqlite_master WHERE type = 'table'"
    assert _scalar(settings, tables + " AND name NOT LIKE 'sqlite_%'") == "alembic_version"
    migrate.upgrade("head", settings)
    assert _version(settings) == HEAD
    migrate.check(settings)


def test_0007_fills_in_which_cancel_took_each_job_along(settings: Settings):
    """#232: a job cancelled at the instant the job it waits on was, by the same cancel.

    Job 1 was cancelled with 2 and 3 behind it, one chain; 4 waits on 1 but
    was cancelled at another time, by itself; 5 was cancelled alone.
    """
    assert migrate.upgrade("0006", settings) == "0006"
    jobs = [
        (1, None, "2026-03-02 10:00:00.000000"),
        (2, 1, "2026-03-02 10:00:00.000000"),
        (3, 2, "2026-03-02 10:00:00.000000"),
        (4, 1, "2026-03-02 10:05:00.000000"),
        (5, None, "2026-03-02 10:00:00.000000"),
    ]
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.begin() as conn:
            for job_id, depends_on, finished_at in jobs:
                conn.execute(
                    text(
                        "INSERT INTO jobs (id, kind, status, priority, attempts, max_attempts,"
                        " run_after, depends_on_id, payload, created_at, finished_at, updated_at)"
                        " VALUES (:id, 'synthetic', 'cancelled', 0, 0, 5, :at, :depends_on,"
                        " '{}', :at, :at, :at)"
                    ),
                    {"id": job_id, "depends_on": depends_on, "at": finished_at},
                )
        assert migrate.upgrade("head", settings) == HEAD
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT id, cancelled_with_id FROM jobs ORDER BY id")).all()
        assert [tuple(row) for row in rows] == [(1, None), (2, 1), (3, 1), (4, None), (5, None)]
        migrate.downgrade("0006", settings)
        with engine.connect() as conn:
            assert "cancelled_with_id" not in {c["name"] for c in inspect(conn).get_columns("jobs")}
            assert conn.execute(text("SELECT count(*) FROM jobs")).scalar() == 5
    finally:
        engine.dispose()
    assert migrate.upgrade("head", settings) == HEAD
    migrate.check(settings)


@pytest.mark.parametrize("left", [0, 1])
def test_0007_never_gives_out_a_purged_job_s_id_again(settings: Settings, left: int):
    """SQLite rebuilds ``jobs`` for 0007: it stays AUTOINCREMENT, with its counter."""
    insert = text(
        "INSERT INTO jobs (id, kind, status, priority, attempts, max_attempts, run_after,"
        " payload, created_at, updated_at) VALUES (:id, 'synthetic', 'succeeded', 0, 0, 5,"
        " '2026-03-02 10:00:00.000000', '{}', '2026-03-02 10:00:00.000000',"
        " '2026-03-02 10:00:00.000000')"
    )
    assert migrate.upgrade("0006", settings) == "0006"
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.begin() as conn:
            for job_id in (1, 9):
                conn.execute(insert, {"id": job_id})
            conn.execute(text("DELETE FROM jobs WHERE id > :left"), {"left": left})  # purged
        for step in (
            lambda: migrate.upgrade("head", settings),
            lambda: migrate.downgrade("0006", settings),
        ):
            step()
            with engine.begin() as conn:
                table = conn.execute(
                    text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'jobs'")
                ).scalar_one()
                assert "AUTOINCREMENT" in table
                new = conn.execute(
                    text(
                        "INSERT INTO jobs (kind, status, priority, attempts, max_attempts,"
                        " run_after, payload, created_at, updated_at) VALUES ('synthetic',"
                        " 'queued', 0, 0, 5, '2026-03-02 10:00:00.000000', '{}',"
                        " '2026-03-02 10:00:00.000000', '2026-03-02 10:00:00.000000')"
                        " RETURNING id"
                    )
                ).scalar_one()
                assert new > 9
                conn.execute(text("DELETE FROM jobs WHERE id = :id"), {"id": new})
    finally:
        engine.dispose()


_STAMP = "'2026-03-02 10:00:00.000000'"


def _performance_rows(conn) -> None:
    """A storage instance and a library for performances to belong to: synthetic."""
    conn.execute(
        text(
            "INSERT INTO plugin_instances (id, kind, plugin, name, config, enabled, created_at,"
            f" updated_at) VALUES (1, 'storage', 'local', 'Synthetic Folder', '{{}}', 1, {_STAMP},"
            f" {_STAMP})"
        )
    )
    conn.execute(
        text(
            "INSERT INTO libraries (id, name, storage_instance_id, path_layout, genre,"
            " created_at, updated_at) VALUES (1, 'Synthetic Library', 1,"
            f" '{{performer}}/{{title}}.m4a', 'DJ Set', {_STAMP}, {_STAMP})"
        )
    )


def _insert_performance(conn, performance_id: int | None = None) -> int:
    columns = "library_id, state, tracklist_chosen, created_at, updated_at"
    values = f"1, 'published', 0, {_STAMP}, {_STAMP}"
    if performance_id is not None:
        columns, values = f"id, {columns}", f"{performance_id}, {values}"
    return conn.execute(
        text(f"INSERT INTO performances ({columns}) VALUES ({values}) RETURNING id")
    ).scalar_one()


@pytest.mark.parametrize("left", [0, 1])
def test_0008_round_trip_keeps_performances_and_never_reuses_their_ids(
    settings: Settings, left: int
):
    """5.8: the artwork columns come and go; SQLite's rebuild keeps AUTOINCREMENT, counter too."""
    assert migrate.upgrade("0007", settings) == "0007"
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.begin() as conn:
            _performance_rows(conn)
            for performance_id in (1, 9):
                _insert_performance(conn, performance_id)
            conn.execute(text("DELETE FROM performances WHERE id > :left"), {"left": left})
        assert migrate.upgrade("head", settings) == HEAD
        with engine.begin() as conn:
            columns = {c["name"] for c in inspect(conn).get_columns("performances")}
            assert {"artwork", "artwork_hash"} <= columns
            conn.execute(
                text(
                    "UPDATE performances SET artwork = 'artwork/performance-1/artwork-00',"
                    " artwork_hash = 'sha256:00'"
                )
            )
        migrate.downgrade("0007", settings)
        with engine.begin() as conn:
            columns = {c["name"] for c in inspect(conn).get_columns("performances")}
            assert not {"artwork", "artwork_hash"} & columns
            assert conn.execute(text("SELECT count(*) FROM performances")).scalar() == left
            table = conn.execute(
                text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'performances'")
            ).scalar_one()
            assert "AUTOINCREMENT" in table
            assert _insert_performance(conn) > 9
    finally:
        engine.dispose()
    assert migrate.upgrade("head", settings) == HEAD
    migrate.check(settings)


def _insert_file(conn, file_id: int, performance_id: int, key: str, status: str) -> None:
    """A publication of ``performance_id`` if it has none, and one file of it: synthetic."""
    conn.execute(
        text(
            "INSERT INTO publications (id, library_id, performance_id, created_at, updated_at)"
            f" SELECT :id, 1, :id, {_STAMP}, {_STAMP} WHERE NOT EXISTS"
            " (SELECT 1 FROM publications WHERE id = :id)"
        ),
        {"id": performance_id},
    )
    conn.execute(
        text(
            "INSERT INTO publication_files (id, library_id, publication_id, rendition, key,"
            " key_folded, content_hash, size, status, created_at, updated_at) VALUES"
            f" (:id, 1, :pub, 'audio', :key, :folded, 'sha256:00', 1, :status, {_STAMP},"
            f" {_STAMP})"
        ),
        {"id": file_id, "pub": performance_id, "key": key, "folded": key.lower(), "status": status},
    )


def test_0009_lets_a_trashed_file_share_its_path_and_keeps_the_counter(settings: Settings):
    """6.6: a trashed file holds no path; SQLite's rebuild keeps AUTOINCREMENT, counter too."""
    assert migrate.upgrade("0008", settings) == "0008"
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.begin() as conn:
            _performance_rows(conn)
            for performance_id in (1, 2):
                _insert_performance(conn, performance_id)
            _insert_file(conn, 9, 1, "Synthetic/Set.m4a", "unchanged")
            conn.execute(text("DELETE FROM publication_files WHERE id = 9"))
            _insert_file(conn, 1, 1, "Synthetic/Set.m4a", "trashed")
            # 0001's constraint holds a trashed file's path.
            with pytest.raises(IntegrityError), conn.begin_nested():
                _insert_file(conn, 2, 2, "synthetic/set.m4a", "unchanged")
        assert migrate.upgrade("head", settings) == HEAD
        with engine.begin() as conn:
            _insert_file(conn, 2, 2, "synthetic/set.m4a", "unchanged")
            # Two files not in the trash still never share a path.
            with pytest.raises(IntegrityError), conn.begin_nested():
                _insert_file(conn, 3, 1, "SYNTHETIC/SET.M4A", "missing")
            conn.execute(text("DELETE FROM publication_files WHERE id = 2"))
            table = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE type = 'table'"
                    " AND name = 'publication_files'"
                )
            ).scalar_one()
            assert "AUTOINCREMENT" in table
            new = conn.execute(
                text(
                    "INSERT INTO publication_files (library_id, publication_id, rendition, key,"
                    " key_folded, content_hash, size, status, created_at, updated_at) VALUES"
                    " (1, 2, 'cue', 'b.cue', 'b.cue', 'sha256:00', 1, 'unchanged',"
                    f" {_STAMP}, {_STAMP}) RETURNING id"
                )
            ).scalar_one()
            assert new > 9
            conn.execute(text("DELETE FROM publication_files WHERE id = :id"), {"id": new})
        migrate.downgrade("0008", settings)
        with engine.begin() as conn:
            assert conn.execute(text("SELECT count(*) FROM publication_files")).scalar() == 1
            with pytest.raises(IntegrityError), conn.begin_nested():
                _insert_file(conn, 2, 2, "synthetic/set.m4a", "unchanged")
    finally:
        engine.dispose()
    assert migrate.upgrade("head", settings) == HEAD
    migrate.check(settings)


def test_0010_keeps_every_performer_and_records_it_as_the_source_s(settings: Settings):
    """#261: the upgrade changes no performer, so nothing is republished; the downgrade loses
    only where each came from, and SQLite's rebuild keeps AUTOINCREMENT, counter too."""
    assert migrate.upgrade("0009", settings) == "0009"
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.begin() as conn:
            _performance_rows(conn)
            for performance_id in (1, 2, 9):
                _insert_performance(conn, performance_id)
            conn.execute(text("UPDATE performances SET performer = 'DJ A b2b DJ B' WHERE id = 1"))
            conn.execute(text("DELETE FROM performances WHERE id = 9"))
        assert migrate.upgrade("head", settings) == HEAD
        with engine.begin() as conn:
            rows = conn.execute(
                text(
                    "SELECT id, performer, source_performer, performer_edited FROM performances"
                    " ORDER BY id"
                )
            ).all()
            assert [tuple(row) for row in rows] == [
                (1, "DJ A b2b DJ B", "DJ A b2b DJ B", False),
                (2, None, None, False),
            ]
            assert conn.execute(text("SELECT count(*) FROM jobs")).scalar() == 0
            assert _insert_performance(conn) > 9  # a row added later is not the operator's
        migrate.downgrade("0009", settings)
        with engine.begin() as conn:
            columns = {c["name"] for c in inspect(conn).get_columns("performances")}
            assert not {"performer_edited", "source_performer"} & columns
            assert conn.execute(
                text("SELECT performer FROM performances WHERE id = 1")
            ).scalar_one() == ("DJ A b2b DJ B")
            table = conn.execute(
                text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'performances'")
            ).scalar_one()
            assert "AUTOINCREMENT" in table
            assert _insert_performance(conn) > 10
    finally:
        engine.dispose()
    assert migrate.upgrade("head", settings) == HEAD
    migrate.check(settings)


def _insert_instance(conn, name: str, *, instance_id: int | None = None, uid: str | None = None):
    values = {"id": instance_id, "name": name, "uid": uid}
    given = [key for key, value in values.items() if value is not None]
    return conn.execute(
        text(
            f"INSERT INTO plugin_instances ({', '.join(given)}, kind, plugin, enabled, config,"
            f" created_at, updated_at) VALUES ({', '.join(':' + key for key in given)},"
            f" 'storage', 'local', 1, '{{\"root\": \"/synthetic\"}}', {_STAMP}, {_STAMP})"
            " RETURNING id"
        ),
        {key: values[key] for key in given},
    ).scalar_one()


def test_0011_keeps_the_id_an_instance_is_known_by_and_never_reuses_a_row_s(settings: Settings):
    """ADR-0027: the marker of a library that exists names its instance's row, so an
    upgrade keeps that id; SQLite's rebuild keeps AUTOINCREMENT, counter too."""
    assert migrate.upgrade("0010", settings) == "0010"
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.begin() as conn:
            for instance_id in (1, 2, 9):
                _insert_instance(conn, f"Folder {instance_id}", instance_id=instance_id)
            conn.execute(text("DELETE FROM plugin_instances WHERE id = 9"))
        assert migrate.upgrade("head", settings) == HEAD
        with engine.begin() as conn:
            rows = conn.execute(text("SELECT id, uid, name FROM plugin_instances ORDER BY id"))
            assert [tuple(row) for row in rows] == [(1, "1", "Folder 1"), (2, "2", "Folder 2")]
            for name, uid in (("Same uid", "1"), ("No uid", None), ("Folder 1", "0" * 32)):
                with pytest.raises(IntegrityError), conn.begin_nested():
                    _insert_instance(conn, name, uid=uid)
            assert _insert_instance(conn, "New", uid="ab" * 16) > 9
        migrate.downgrade("0010", settings)
        with engine.begin() as conn:
            assert "uid" not in {c["name"] for c in inspect(conn).get_columns("plugin_instances")}
            assert conn.execute(text("SELECT count(*) FROM plugin_instances")).scalar() == 3
            table = conn.execute(
                text(
                    "SELECT sql FROM sqlite_master WHERE type = 'table'"
                    " AND name = 'plugin_instances'"
                )
            ).scalar_one()
            assert "AUTOINCREMENT" in table
            assert _insert_instance(conn, "Newer") > 10
    finally:
        engine.dispose()
    assert migrate.upgrade("head", settings) == HEAD
    migrate.check(settings)


def test_0012_keeps_a_deleted_player_s_deliveries_and_the_counter(settings: Settings):
    """CFG-12: a delivery outlives its player once the key is SET NULL; the downgrade drops
    such deliveries, which the older schema cannot hold, and keeps AUTOINCREMENT."""
    assert migrate.upgrade("0011", settings) == "0011"
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.begin() as conn:
            storage = _insert_instance(conn, "Synthetic Folder", uid="a" * 32)
            player = _insert_instance(conn, "Synthetic Player", uid="b" * 32)
            library = conn.execute(
                text(
                    "INSERT INTO libraries (name, storage_instance_id, path_layout, genre,"
                    f" created_at, updated_at) VALUES ('Synthetic Library', {storage}, '{{title}}',"
                    f" 'DJ Set', {_STAMP}, {_STAMP}) RETURNING id"
                )
            ).scalar_one()

            def deliver(player_instance_id: object, player_name: object = None) -> int:
                return conn.execute(
                    text(
                        "INSERT INTO deliveries (library_id, player_instance_id, player_name,"
                        " event, change, status, created_at) VALUES (:library, :player, :name,"
                        f" 'published', '{{}}', 'delivered', {_STAMP}) RETURNING id"
                    ),
                    {"library": library, "player": player_instance_id, "name": player_name},
                ).scalar_one()

            conn.execute(
                text(
                    "INSERT INTO deliveries (library_id, player_instance_id, event, change,"
                    f" status, created_at) VALUES ({library}, {player}, 'published', '{{}}',"
                    f" 'delivered', {_STAMP})"
                )
            )
        assert migrate.upgrade("head", settings) == HEAD
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.execute(text("UPDATE deliveries SET player_name = 'Synthetic Player'"))
            conn.execute(text(f"DELETE FROM plugin_instances WHERE id = {player}"))
            rows = conn.execute(text("SELECT player_instance_id, player_name FROM deliveries"))
            assert [tuple(row) for row in rows] == [(None, "Synthetic Player")]
            with pytest.raises(IntegrityError), conn.begin_nested():
                deliver(None)  # a delivery names its player one way or the other
            assert deliver(None, "Synthetic Player") > 1
        migrate.downgrade("0011", settings)
        with engine.begin() as conn:
            assert "player_name" not in {c["name"] for c in inspect(conn).get_columns("deliveries")}
            assert conn.execute(text("SELECT count(*) FROM deliveries")).scalar() == 0
            table = conn.execute(
                text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'deliveries'")
            ).scalar_one()
            assert "AUTOINCREMENT" in table and "CASCADE" in table
            # The counter survived both rebuilds.
            assert (
                conn.execute(
                    text(
                        "INSERT INTO deliveries (library_id, player_instance_id, event, change,"
                        f" status, created_at) VALUES ({library}, {storage}, 'published', '{{}}',"
                        f" 'delivered', {_STAMP}) RETURNING id"
                    )
                ).scalar_one()
                > 2
            )
    finally:
        engine.dispose()
    assert migrate.upgrade("head", settings) == HEAD
    migrate.check(settings)


def test_creates_parent_dir_of_explicit_sqlite_url(tmp_path: Path):
    db = tmp_path / "elsewhere" / "deep" / "bt.db"
    settings = Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}")
    )
    with pytest.raises(CommandError, match="not up to date"):
        migrate.check(settings)  # every entry point creates the directory, --check too
    assert db.parent.is_dir()
    migrate.upgrade("head", settings)
    assert db.is_file()
    assert not (tmp_path / "data").exists()


def test_batch_rebuild_keeps_cascade_children(settings: Settings, scripts_with):
    scripts_with(CASCADE_MIGRATION)
    assert migrate.upgrade("head", settings) == "0001"
    assert _scalar(settings, "SELECT count(*) FROM child") == 3
    assert "name" in {c["name"] for c in _columns(settings, "parent")}
    # the foreign key survived the rebuild
    assert _scalar(settings, "SELECT count(*) FROM pragma_foreign_key_list('child')") == 1


def _columns(settings: Settings, table: str):
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.connect() as conn:
            return inspect(conn).get_columns(table)
    finally:
        engine.dispose()


def test_foreign_key_violations_roll_the_migration_back(settings: Settings, scripts_with):
    scripts_with(ORPHAN_MIGRATION)
    with pytest.raises(migrate.MigrationError, match="foreign key violations") as caught:
        migrate.upgrade("head", settings)
    assert isinstance(caught.value, BoardtapeError)
    assert caught.value.code == "db.migration_failed"
    assert caught.value.retryable is False
    assert _version(settings) is None  # one transaction: 0000 was rolled back too
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.connect() as conn:
            assert "child" not in inspect(conn).get_table_names()
    finally:
        engine.dispose()


async def test_upgrade_async_inside_a_running_loop(settings: Settings, scripts_with):
    scripts_with(CASCADE_MIGRATION)
    assert await migrate.upgrade_async(settings.database_url) == "0001"
    assert _scalar(settings, "SELECT count(*) FROM child") == 3
    assert await migrate.reset_async(settings.database_url) == "base"


async def test_upgrade_async_with_the_apps_engine(settings: Settings, scripts_with):
    """A shared engine (foreign keys on) is migrated with them off, then restored."""
    scripts_with(CASCADE_MIGRATION)
    engine = create_engine(settings.database_url, pool_size=1, max_overflow=0)
    try:
        assert await migrate.upgrade_async(engine) == "0001"
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT count(*) FROM child"))).scalar() == 3
            assert (await conn.execute(text("PRAGMA foreign_keys"))).scalar() == 1
    finally:
        await engine.dispose()


_UPGRADE_WHEN_TOLD = """
import asyncio, pathlib, sys, time
from boardtape.db import migrate
scripts, url, ready, go = sys.argv[1:]
migrate.SCRIPT_LOCATION = pathlib.Path(scripts)
pathlib.Path(ready).touch()
while not pathlib.Path(go).exists():
    time.sleep(0.01)
print(asyncio.run(migrate.upgrade_async(url)))
"""


def _concurrent_upgrades(url: str, scripts: Path, tmp_path: Path, runs: int = 2) -> list[str]:
    """Run ``upgrade head`` in ``runs`` processes at once, like containers starting together.

    Separate processes (not threads): that is the real-world case, and a failed
    run must fail rather than hang the test.
    """
    go = tmp_path / "go"
    ready = [tmp_path / f"ready-{n}" for n in range(runs)]
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _UPGRADE_WHEN_TOLD, str(scripts), url, str(r), str(go)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for r in ready
    ]
    try:
        deadline = time.monotonic() + 60
        while not all(r.exists() for r in ready):  # every process has imported everything
            assert time.monotonic() < deadline, "migration processes did not start"
            assert all(p.poll() is None for p in procs), [p.communicate() for p in procs]
            time.sleep(0.01)
        go.touch()
        results = [p.communicate(timeout=60) for p in procs]
    finally:
        for p in procs:
            p.kill()
    for p, (_out, err) in zip(procs, results, strict=True):
        assert p.returncode == 0, err
    return [out.strip() for out, _err in results]


@pytest.mark.parametrize("existing", [False, True], ids=["fresh-file", "at-0000"])
def test_concurrent_upgrades_wait_instead_of_failing(
    settings: Settings, scripts_with, tmp_path: Path, existing: bool
):
    """Two containers starting at once: the second migration waits for the first."""
    scripts = scripts_with(SLOW_MIGRATION)
    if existing:
        assert migrate.upgrade("0000", settings) == "0000"
    runs = _concurrent_upgrades(settings.database_url, scripts, tmp_path)
    assert runs == ["0001", "0001"]
    assert _version(settings) == "0001"
    assert _scalar(settings, "SELECT count(*) FROM slow") == 0


def test_a_newer_database_is_an_unknown_revision_error(settings: Settings):
    """The startup migration tells "newer than this version" apart by its code."""
    assert migrate.upgrade("head", settings) == HEAD
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("UPDATE alembic_version SET version_num = '9999'")
    finally:
        engine.dispose()
    for attempt in (lambda: migrate.upgrade("head", settings), lambda: migrate.status(settings)):
        with pytest.raises(migrate.UnknownRevisionError, match="newer than this version") as caught:
            attempt()
        assert isinstance(caught.value, migrate.MigrationError)
        assert caught.value.code == "db.unknown_revision"
    assert _version(settings) == "9999"  # refused before anything changed


# ---------------------------------------------------------------- full resets (CLI-3)


#: The steps from the real head down to the empty baseline 0000.
HEAD_DEPTH = len(list(ScriptDirectory.from_config(migrate.alembic_config()).walk_revisions())) - 1


@pytest.mark.parametrize("target", ["base", "0000", f"-{HEAD_DEPTH}", f"-{HEAD_DEPTH + 1}"])
def test_downgrade_refuses_a_full_reset(settings: Settings, target: str):
    assert migrate.upgrade("head", settings) == HEAD
    with pytest.raises(migrate.ResetRefusedError, match="would drop every table") as caught:
        migrate.downgrade(target, settings)
    assert isinstance(caught.value, BoardtapeError)
    assert not isinstance(caught.value, migrate.MigrationError)  # refused, not failed
    assert caught.value.code == "db.reset_refused"
    assert _version(settings) == HEAD
    assert _scalar(settings, "SELECT count(*) FROM sqlite_master WHERE name = 'users'") == 1


def test_a_named_reset_target_is_refused_before_connecting(tmp_path: Path):
    db = tmp_path / "never" / "bt.db"
    settings = Settings(
        data_dir=tmp_path / "data", database=DatabaseSettings(url=f"sqlite+aiosqlite:///{db}")
    )
    for target in ("base", "0000"):
        with pytest.raises(migrate.ResetRefusedError):
            migrate.downgrade(target, settings)
    assert not db.parent.exists()


def test_the_schema_revision_is_the_first_with_tables():
    """SCHEMA_REVISION is the real scripts' 0001, and only 0000 lies below it."""
    script = ScriptDirectory.from_config(migrate.alembic_config())
    assert script.get_revision(migrate.SCHEMA_REVISION) is not None
    assert migrate._below_schema(script) == {"0000"}


def test_without_a_schema_revision_every_downgrade_is_a_reset(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _baseline_scripts(tmp_path, monkeypatch)
    assert migrate.upgrade("head", settings) == "0000"
    with pytest.raises(migrate.ResetRefusedError):
        migrate.downgrade("-1", settings)
    assert _version(settings) == "0000"
    assert migrate.reset(settings) == "base"


# ---------------------------------------------------------------- startup backups (CLI-2)


def _sqlite_file(settings: Settings) -> Path:
    return Path(settings.database_url.split(":///", 1)[1])


def test_backup_is_a_private_single_file_snapshot_with_the_wal(settings: Settings):
    """Changes still in the -wal file are in the backup, which needs no -wal of its own."""
    import sqlite3

    assert migrate.upgrade("0000", settings) == "0000"
    database = _sqlite_file(settings)
    writer = sqlite3.connect(database)
    try:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("CREATE TABLE synthetic (name TEXT)")
        writer.execute("INSERT INTO synthetic VALUES ('Synthetic Set')")
        writer.commit()  # held open: not checkpointed into the main file
        backup = migrate.backup_sqlite(database)
    finally:
        writer.close()
    assert backup.parent == database.parent
    assert re.fullmatch(r"boardtape\.db\.backup-\d{8}T\d{6}\.\d{6}Z", backup.name)
    assert not backup.with_name(backup.name + "-wal").exists()
    if os.name == "posix":
        assert backup.stat().st_mode & 0o777 == 0o600
    reader = sqlite3.connect(backup)
    try:
        assert reader.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert reader.execute("SELECT name FROM synthetic").fetchall() == [("Synthetic Set",)]
        assert reader.execute("SELECT version_num FROM alembic_version").fetchone() == ("0000",)
    finally:
        reader.close()


def test_backups_keep_the_newest(settings: Settings, monkeypatch: pytest.MonkeyPatch):
    from datetime import UTC, datetime, timedelta

    assert migrate.upgrade("0000", settings) == "0000"
    database = _sqlite_file(settings)
    clock = [datetime(2026, 1, 1, tzinfo=UTC)]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0]

    monkeypatch.setattr(migrate, "datetime", Clock)
    taken = []
    for _ in range(5):
        taken.append(migrate.backup_sqlite(database))
        clock[0] += timedelta(days=1)
        assert migrate.backups(database) == taken[-migrate.KEEP_BACKUPS :]
    assert [p.name for p in migrate.backups(database)] == [
        f"boardtape.db.backup-2026010{d}T000000.000000Z" for d in (3, 4, 5)
    ]
    with pytest.raises(ValueError, match="keep"):
        migrate.backup_sqlite(database, keep=0)


def test_a_failed_backup_leaves_nothing_and_prunes_nothing(settings: Settings, tmp_path: Path):
    import sqlite3

    database = tmp_path / "a-directory.db"
    database.mkdir()  # SQLite can't open a directory
    old = tmp_path / "a-directory.db.backup-20260101T000000.000000Z"
    old.write_bytes(b"synthetic")
    with pytest.raises(sqlite3.Error):
        migrate.backup_sqlite(database, keep=1)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a-directory.db", old.name]


PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")


@pytest.mark.skipif(not PG_URL.startswith("postgresql"), reason="no Postgres test database")
def test_postgres_up_down_up_and_no_drift(tmp_path: Path):
    settings = Settings(data_dir=tmp_path, database=DatabaseSettings(url=PG_URL))
    assert migrate.upgrade("head", settings) == HEAD
    assert migrate.reset(settings) == "base"
    migrate.upgrade("head", settings)
    migrate.check(settings)


@pytest.mark.skipif(not PG_URL.startswith("postgresql"), reason="no Postgres test database")
def test_postgres_concurrent_upgrades_wait_instead_of_failing(tmp_path: Path, scripts_with):
    settings = Settings(data_dir=tmp_path, database=DatabaseSettings(url=PG_URL))
    migrate.reset(settings)  # with the real scripts, which know its revision
    scripts = scripts_with(SLOW_MIGRATION)
    try:
        assert _concurrent_upgrades(PG_URL, scripts, tmp_path) == ["0001", "0001"]
    finally:
        assert migrate.reset(settings) == "base"


@pytest.mark.skipif(not PG_URL.startswith("postgresql"), reason="no Postgres test database")
async def test_postgres_upgrade_async(tmp_path: Path):
    engine = create_engine(PG_URL)
    try:
        assert await migrate.upgrade_async(engine) == HEAD
    finally:
        await engine.dispose()


# ---------------------------------------------------------------- revision scripts


def test_migrations_have_exactly_one_head():
    """Two heads (two branches both revising the same parent) break `upgrade head`."""
    script = ScriptDirectory.from_config(migrate.alembic_config())
    assert len(script.get_heads()) == 1, script.get_heads()


def test_revision_ids_are_sequential_four_digit_numbers():
    """The convention CONTRIBUTING documents: 0000, 0001, ... in one line of history."""
    cfg = migrate.alembic_config()
    script = ScriptDirectory.from_config(cfg)
    chain = list(reversed(list(script.walk_revisions())))  # base first
    assert [r.revision for r in chain] == [f"{n:04d}" for n in range(len(chain))]
    for rev in chain:
        assert rev.path is not None
        assert Path(rev.path).name.startswith(f"{rev.revision}_"), rev.path


@pytest.mark.skipif(importlib.util.find_spec("ruff") is None, reason="ruff is not installed")
@pytest.mark.parametrize("hooks", [True, False], ids=["post-write-hooks", "template-only"])
def test_new_revision_passes_ruff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hooks: bool):
    """`alembic revision` output passes the repository's ruff check and format.

    template-only proves script.py.mako on its own; post-write-hooks runs
    alembic.ini's ruff hooks the way a contributor's `alembic revision` does.
    """
    scripts = _baseline_scripts(tmp_path, monkeypatch)
    cfg = migrate.alembic_config()
    assert cfg.get_section_option("post_write_hooks", "hooks") == "ruff_fix, ruff_format"
    if not hooks:
        cfg.set_section_option("post_write_hooks", "hooks", "")
    command.revision(cfg, message="add widgets", rev_id="0001")
    (new,) = (scripts / "versions").glob("0001_*.py")
    assert new.name == "0001_add_widgets.py"
    assert re.search(r'^down_revision: .* = "0000"$', new.read_text(), re.MULTILINE)
    config = REPO_ROOT / "pyproject.toml"
    for args in (["check", "--no-cache"], ["format", "--check", "--no-cache"]):
        ruff = [sys.executable, "-m", "ruff", *args, "--config", str(config), str(new)]
        result = subprocess.run(ruff, capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stdout + result.stderr


WIDGET_MIGRATION = """
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = "0000"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "widget",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(50), nullable=False),
    )


def downgrade():
    op.drop_table("widget")
"""


def test_autogenerate_on_sqlite_renders_batch_operations(
    settings: Settings, scripts_with, monkeypatch: pytest.MonkeyPatch
):
    """SQLite can't ALTER most things: generated migrations must use batch mode.

    Runs against a temporary copy of the scripts (never the real versions dir),
    with a changed model standing in for boardtape.db.models.Base.
    """
    import sqlalchemy as sa
    from sqlalchemy.orm import DeclarativeBase

    from boardtape.db import models

    real_revisions = sorted((ALEMBIC_DIR / "versions").glob("*.py"))
    scripts = scripts_with(WIDGET_MIGRATION)
    assert migrate.upgrade("head", settings) == "0001"

    class ChangedBase(DeclarativeBase):
        metadata = sa.MetaData(naming_convention=models.NAMING_CONVENTION)

    sa.Table(
        "widget",
        ChangedBase.metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),  # widened
        sa.Column("colour", sa.String(20), nullable=True),  # added
    )
    monkeypatch.setattr(models, "Base", ChangedBase)  # env.py imports it by name

    def generate(cfg) -> None:
        # This tests batch mode, not the ruff hooks (test_new_revision_passes_ruff
        # does): without them it also runs where ruff isn't installed.
        cfg.set_section_option("post_write_hooks", "hooks", "")
        command.revision(cfg, message="widget colour", autogenerate=True, rev_id="0002")

    asyncio.run(migrate.run_migration_work(settings.database_url, migrate._alembic(generate)))
    (generated,) = (scripts / "versions").glob("0002_*.py")
    source = generated.read_text(encoding="utf-8")
    assert re.search(r"with op\.batch_alter_table\([\"']widget[\"']", source), source
    assert "batch_op.add_column(" in source and "batch_op.alter_column(" in source
    assert not re.search(r"(?<!batch_)op\.(add|alter)_column\(", source), source
    assert sorted((ALEMBIC_DIR / "versions").glob("*.py")) == real_revisions  # untouched


STAMPED_MIGRATION = """
import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = "0000"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "stamped",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("stamped")
"""


def _utc_base(monkeypatch: pytest.MonkeyPatch, *extra):
    """Stand a model with ``UTCDateTime`` columns in for boardtape.db.models.Base."""
    import sqlalchemy as sa
    from sqlalchemy.orm import DeclarativeBase

    from boardtape.db import models
    from boardtape.db.types import UTCDateTime

    class UTCBase(DeclarativeBase):
        metadata = sa.MetaData(naming_convention=models.NAMING_CONVENTION)

    sa.Table(
        "stamped",
        UTCBase.metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("at", UTCDateTime(), nullable=False),
        *extra,
    )
    monkeypatch.setattr(models, "Base", UTCBase)  # env.py imports it by name


def test_utc_datetime_matches_a_plain_timezone_column(
    settings: Settings, scripts_with, monkeypatch: pytest.MonkeyPatch
):
    """A migration writes ``sa.DateTime(timezone=True)``; the model's UTCDateTime is no drift."""
    scripts_with(STAMPED_MIGRATION)
    assert migrate.upgrade("head", settings) == "0001"
    _utc_base(monkeypatch)
    migrate.check(settings)


def test_autogenerate_renders_utc_datetime_without_importing_boardtape(
    settings: Settings, scripts_with, monkeypatch: pytest.MonkeyPatch
):
    """Migrations must not import the app (docs/database.md): the type renders as plain SA."""
    import sqlalchemy as sa

    from boardtape.db.types import UTCDateTime

    scripts = scripts_with(STAMPED_MIGRATION)
    assert migrate.upgrade("head", settings) == "0001"
    _utc_base(monkeypatch, sa.Column("seen", UTCDateTime(), nullable=True))

    def generate(cfg) -> None:
        cfg.set_section_option("post_write_hooks", "hooks", "")
        command.revision(cfg, message="stamped seen", autogenerate=True, rev_id="0002")

    asyncio.run(migrate.run_migration_work(settings.database_url, migrate._alembic(generate)))
    (generated,) = (scripts / "versions").glob("0002_*.py")
    source = generated.read_text(encoding="utf-8")
    assert re.search(r"sa\.Column\([\"']seen[\"'], sa\.DateTime\(timezone=True\)", source), source
    assert "UTCDateTime" not in source and "boardtape" not in source, source
