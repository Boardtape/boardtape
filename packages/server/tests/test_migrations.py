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


# ---------------------------------------------------------------- the squash (work package 7.8)


def _stamp(settings: Settings, revision: str, *statements: str) -> None:
    """Run ``statements``, then put the database at ``revision`` as an alpha would have."""
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.begin() as conn:
            for statement in statements:
                conn.exec_driver_sql(statement)
            conn.exec_driver_sql(f"UPDATE alembic_version SET version_num = '{revision}'")
    finally:
        engine.dispose()


def _tables(settings: Settings) -> list[str]:
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.connect() as conn:
            return sorted(inspect(conn).get_table_names())
    finally:
        engine.dispose()


def test_the_squash_is_the_only_revision_above_the_baseline():
    """0.1.0b1 on: 0000 (0.1.0a1's), then the squashed 0001, which every later one follows."""
    script = ScriptDirectory.from_config(migrate.alembic_config())
    chain = [r.revision for r in reversed(list(script.walk_revisions()))]
    assert chain[:2] == ["0000", migrate.SCHEMA_REVISION]
    assert not migrate.ALPHA_REVISIONS & set(chain), "an alpha's revision id is used again"
    assert {f"{n:04d}" for n in range(2, 13)} == migrate.ALPHA_REVISIONS


def test_the_squash_names_a_column_it_creates(settings: Settings):
    """SQUASH_MARK tells the squashed 0001 from the alphas'; it must name a real column."""
    script = ScriptDirectory.from_config(migrate.alembic_config())
    table, column = script.get_revision(migrate.SCHEMA_REVISION).module.SQUASH_MARK
    assert migrate.upgrade(migrate.SCHEMA_REVISION, settings) == migrate.SCHEMA_REVISION
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.connect() as conn:
            assert column in {c["name"] for c in inspect(conn).get_columns(table)}
    finally:
        engine.dispose()
    assert migrate.status(settings) == (migrate.SCHEMA_REVISION, HEAD)


def test_every_table_of_the_squash_never_reuses_an_id_on_sqlite(settings: Settings):
    """Each table is AUTOINCREMENT, as the alphas' rebuilds kept it (docs/database.md)."""
    assert migrate.upgrade("head", settings) == HEAD
    engine = create_sync_engine(_sync_url(settings))
    try:
        with engine.connect() as conn:
            tables = conn.exec_driver_sql(
                "SELECT name, sql FROM sqlite_master WHERE type = 'table'"
                " AND name NOT IN ('alembic_version', 'sqlite_sequence')"
            ).all()
    finally:
        engine.dispose()
    assert len(tables) == 21  # 0001's twenty, and 0013's subscription_seen_items
    assert [name for name, sql in tables if "AUTOINCREMENT" not in sql.upper()] == []


def test_a_database_from_0_1_0a1_upgrades(settings: Settings):
    """0.1.0a1 shipped the empty baseline alone (OPS-5): its database upgrades to head."""
    assert migrate.upgrade("0000", settings) == "0000"
    assert _tables(settings) == ["alembic_version"]
    assert migrate.status(settings) == ("0000", HEAD)
    assert migrate.upgrade("head", settings) == HEAD
    assert "deliveries" in _tables(settings)
    migrate.check(settings)


def _refused_as_an_alpha(settings: Settings, revision: str) -> None:
    """Every entry point refuses the database as an alpha's, and none changes it."""
    tables = _tables(settings)
    attempts = {
        "upgrade": lambda: migrate.upgrade("head", settings),
        "status": lambda: migrate.status(settings),
        "check": lambda: migrate.check(settings),
        "downgrade": lambda: migrate.downgrade("-1", settings),
        "reset": lambda: migrate.reset(settings),
    }
    for name, attempt in attempts.items():
        with pytest.raises(migrate.AlphaDatabaseError) as caught:
            attempt()
        error = caught.value
        assert isinstance(error, migrate.MigrationError), name
        assert not isinstance(error, migrate.UnknownRevisionError), name
        assert error.code == "db.alpha_database", name
        assert error.message.startswith(
            f"the database is at revision {revision}, from an alpha of Boardtape, and an "
            "alpha's database cannot be upgraded: "
        ), name
        assert "newer" not in error.message, name
        assert ".boardtape-library" in error.message and "docs/database.md" in error.message
        assert error.hint == 'See "A database from an alpha" in docs/database.md.'
    assert _version(settings) == revision  # refused before anything changed
    assert _tables(settings) == tables


@pytest.mark.parametrize("revision", sorted(migrate.ALPHA_REVISIONS))
def test_a_database_at_an_alpha_s_revision_is_refused_as_an_alpha_s(
    settings: Settings, revision: str
):
    """0.1.0a2 shipped 0001 to 0004, 0.1.0a3 0001 to 0010; 0011 and 0012 never shipped.

    No script has these ids any more, so without the squash's own message the
    database would be called newer than this version (#321).
    """
    assert migrate.upgrade("head", settings) == HEAD
    _stamp(settings, revision)
    _refused_as_an_alpha(settings, revision)


def test_a_database_at_the_alphas_0001_is_refused_as_an_alpha_s(settings: Settings):
    """The alphas' 0001 has the squash's id, not its schema: it lacks what 0002 to 0012 added."""
    assert migrate.upgrade("0000", settings) == "0000"
    _stamp(
        settings,
        "0001",
        "CREATE TABLE deliveries (id INTEGER PRIMARY KEY AUTOINCREMENT, change JSON NOT NULL)",
        "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT)",
    )
    _refused_as_an_alpha(settings, "0001")


def test_a_database_at_0001_without_the_marked_table_is_refused_as_an_alpha_s(
    settings: Settings,
):
    assert migrate.upgrade("0000", settings) == "0000"
    _stamp(settings, "0001")
    _refused_as_an_alpha(settings, "0001")


def test_scripts_without_a_squash_mark_are_taken_at_their_word(settings: Settings, scripts_with):
    """The tests' own 0001 names no column, so a database at it is not checked for one."""
    scripts_with(SLOW_MIGRATION)
    assert migrate.upgrade("head", settings) == "0001"
    assert migrate.status(settings) == ("0001", "0001")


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
@pytest.mark.parametrize("revision", ["0001", "0004", "0010"])
def test_postgres_refuses_a_database_from_an_alpha(tmp_path: Path, revision: str):
    """0.1.0a2's and 0.1.0a3's last revisions, and the alphas' own 0001, on PostgreSQL."""
    settings = Settings(data_dir=tmp_path, database=DatabaseSettings(url=PG_URL))
    migrate.reset(settings)
    assert migrate.upgrade("0000", settings) == "0000"
    engine = create_sync_engine(PG_URL)
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE deliveries (id BIGSERIAL PRIMARY KEY)")
            conn.exec_driver_sql(f"UPDATE alembic_version SET version_num = '{revision}'")
        try:
            for attempt in (
                lambda: migrate.upgrade("head", settings),
                lambda: migrate.status(settings),
                lambda: migrate.check(settings),
            ):
                with pytest.raises(migrate.AlphaDatabaseError, match="from an alpha"):
                    attempt()
            with engine.connect() as conn:
                version = conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
                assert version == revision
        finally:
            with engine.begin() as conn:
                conn.exec_driver_sql("DROP TABLE deliveries")
                conn.exec_driver_sql("UPDATE alembic_version SET version_num = '0000'")
    finally:
        engine.dispose()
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
    """The convention docs/database.md documents: 0000, 0001, 0013, ... in one line of history.

    The alphas' 0002 to 0012 were squashed into 0001 and are never used again,
    so the revision after 0001 is 0013.
    """
    cfg = migrate.alembic_config()
    script = ScriptDirectory.from_config(cfg)
    chain = list(reversed(list(script.walk_revisions())))  # base first
    after_the_squash = [f"{n:04d}" for n in range(13, 13 + len(chain) - 2)]
    assert [r.revision for r in chain] == ["0000", "0001", *after_the_squash]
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
