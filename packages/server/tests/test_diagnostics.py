# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The diagnostics report, from the API and ``boardtape doctor`` (work package 7.2).

CFG-10, CFG-11, CLI-7 and SEC-7: one report from both, a distinct message for
each kind of problem, the exit code, an integration switched off, a stopped
server, and a ``doctor`` that changes nothing. ``test_secrets_in_output.py``
feeds secrets through the report too.

The tools' versions are made up (``fake_tools``), so no test depends on which
ffmpeg, yt-dlp or Deno the machine has. All data is synthetic; nothing
contacts the network.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import os
import re
import socket
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from typer.testing import CliRunner

import boardtape.builtin.source_youtube.versions as youtube_versions
import boardtape.cli.doctor as doctor_module
import boardtape.config.settings as settings_module
import boardtape.diagnostics.checks as checks_module
from boardtape.api import ui
from boardtape.api.app import create_app
from boardtape.auth.setup import create_administrator
from boardtape.builtin.source_youtube.versions import Component
from boardtape.cli import app as cli
from boardtape.config import Settings
from boardtape.config.settings import DatabaseSettings, ServerSettings
from boardtape.db import migrate
from boardtape.db.engine import create_engine, immediate
from boardtape.db.models import PluginInstance
from boardtape.diagnostics import CheckStatus, DiagnosticCheck, build_report, database_kind
from boardtape.jobs.redact import REDACTED, REDACTOR

PG_URL = os.environ.get("BOARDTAPE_TEST_DATABASE_URL", "")
USERNAME = "synthetic-diagnostics-admin"
PASSWORD = "synthetic diagnostics password 7.2"
INSTANCES = "/api/v1/plugins/instances"
DIAGNOSTICS = "/api/v1/system/diagnostics"


def free_port() -> int:
    """A port nothing listens on: doctor asks it, and no server answers."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(autouse=True)
def fake_tools(monkeypatch: pytest.MonkeyPatch) -> dict[str, str | None]:
    """What each tool prints for its version; None for one that cannot be started."""
    printed: dict[str, str | None] = {
        "ffmpeg": "ffmpeg version 9.9-synthetic Copyright (c) the FFmpeg developers",
        "ffprobe": "ffprobe version 9.9-synthetic Copyright (c) the FFmpeg developers",
    }

    async def run_version(argv: list[str]) -> str | None:
        return printed.get(Path(argv[0]).name)

    async def check_versions(executable: Path | None) -> list[Component]:
        del executable
        return [
            Component("yt-dlp", "yt-dlp", "ok", "2099.01.01", "The synthetic one."),
            Component("deno", "Deno", "ok", "9.9.9"),
        ]

    monkeypatch.setattr(checks_module, "_printed", run_version)
    monkeypatch.setattr(youtube_versions, "check_versions", check_versions)
    return printed


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """A migrated installation, at a port no server listens on; doctor reads the same."""
    data = tmp_path / "data"
    data.mkdir()
    port = free_port()
    url = f"sqlite+aiosqlite:///{data / 'boardtape.db'}"
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(data))
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", url)
    monkeypatch.setenv("BOARDTAPE__SERVER__PORT", str(port))
    monkeypatch.setattr(ui, "BUNDLED_WEB", tmp_path / "no-bundled-ui")
    settings = Settings(
        data_dir=data, database=DatabaseSettings(url=url), server=ServerSettings(port=port)
    )
    migrate.upgrade("head", settings)
    settings_module.get_settings.cache_clear()  # doctor reads the environment above
    return settings


def in_db(settings: Settings, work: Any) -> Any:
    async def go() -> Any:
        engine = create_engine(settings.database_url)
        try:
            async with engine.connect() as conn:
                await immediate(conn)
                async with AsyncSession(bind=conn) as db:
                    result = await work(db)
                    await db.commit()
                    return result
        finally:
            await engine.dispose()

    return asyncio.run(go())


class Server(TestClient):
    """A running server, signed in as an administrator, that a test may stop."""

    running = False

    def start(self) -> None:
        self.__enter__()
        self.running = True
        r = self.post("/api/v1/auth/sign-in", json={"username": USERNAME, "password": PASSWORD})
        assert r.status_code == 204, r.text

    def stop(self) -> None:
        if self.running:
            self.running = False
            self.__exit__(None, None, None)


@pytest.fixture
def server(settings: Settings) -> Iterator[Server]:
    """The server, started. Its start makes the YouTube source, as in production."""
    in_db(settings, lambda db: create_administrator(db, USERNAME, PASSWORD))
    client = Server(create_app(settings), base_url="http://localhost")
    client.start()
    try:
        yield client
    finally:
        client.stop()


def a_library(client: TestClient, root: Path, name: str = "Synthetic Library") -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    r = client.post(
        INSTANCES,
        json={
            "kind": "storage",
            "plugin": "local",
            "name": f"{name} folder",
            "config": {"root": str(root)},
        },
    )
    assert r.status_code == 201, r.text
    r = client.post("/api/v1/libraries", json={"name": name, "storage_instance_id": r.json()["id"]})
    assert r.status_code == 201, r.text
    return r.json()


def doctor() -> tuple[int, str]:
    result = CliRunner().invoke(cli, ["doctor"])
    return result.exit_code, result.output


def by_id(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in report["checks"]}


def doctor_checks(settings: Settings) -> dict[str, DiagnosticCheck]:
    report = asyncio.run(doctor_module.make_report(settings))
    return {c.id: c for c in report.checks}


#: Free space changes between two reports: the rest must not.
_SPACE = re.compile(r"[0-9.]+ \w+ free of [0-9.]+ \w+")


def comparable(text: str) -> str:
    return _SPACE.sub("SPACE", text.split("\n", 1)[1])


# ---------------------------------------------------------------- one report from both


def test_the_api_and_doctor_give_the_same_report(
    server: Server, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    a_library(server, tmp_path / "library")
    health = server.get("/api/v1/system/health").json()
    # doctor asks the server's health route on this machine; here, the test's server.
    monkeypatch.setattr(doctor_module, "server_health", lambda _settings: health)

    r = server.get(DIAGNOSTICS)
    assert r.status_code == 200, r.text
    api = r.json()
    code, printed = doctor()

    assert comparable(printed) == comparable(api["text"])
    assert code == 0 and api["status"] in ("ok", "warning")
    checks = by_id(api)
    assert checks["jobs.worker"]["status"] == "ok" and checks["jobs.worker"]["value"] == "running"
    assert checks["jobs.scheduler"]["status"] == "ok"
    assert checks["database.migrations"]["status"] == "ok"
    assert checks["tool.ffmpeg"]["value"] == "9.9-synthetic"
    (library,) = [c for c in api["checks"] if c["id"].startswith("library.")]
    assert library["status"] == "ok" and "free of" in library["value"]
    # The YouTube source the server made at its start, never checked yet.
    (youtube,) = [c for c in api["checks"] if c["value"] == "source youtube"]
    assert youtube["status"] == "unknown" and youtube["message"] == "It has not been checked yet."
    assert {c["group"] for c in api["checks"]} == {
        "versions",
        "tools",
        "database",
        "storage",
        "jobs",
        "plugins",
    }


def test_only_an_administrator_reads_the_report(server: Server):
    server.post("/api/v1/auth/sign-out")
    assert server.get(DIAGNOSTICS).status_code == 401


# ---------------------------------------------------------------- doctor on its own


#: SQLite makes these beside the database while a connection is open, and removes them
#: when the last one closes; that changes the folder's time, not what it holds.
_TRANSIENT = ("-wal", "-shm")


def snapshot(*roots: Path) -> dict[str, tuple[int, int, str]]:
    """Every file and folder under ``roots``: its mode, and a file's time and content."""
    found: dict[str, tuple[int, int, str]] = {}
    for root in roots:
        for path in sorted([root, *root.rglob("*")]):
            if path.name.endswith(_TRANSIENT):
                continue
            st = path.lstat()
            if path.is_dir():
                found[str(path)] = (st.st_mode, 0, "")
            else:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                found[str(path)] = (st.st_mode, st.st_mtime_ns, digest)
    return found


def dump(database: Path) -> list[str]:
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as conn:
        return list(conn.iterdump())


def test_doctor_against_a_stopped_server_says_so_and_changes_nothing(
    server: Server, settings: Settings, tmp_path: Path
):
    a_library(server, tmp_path / "library")
    server.stop()  # nothing answers at its port
    rows = dump(settings.data_dir / "boardtape.db")  # first: reading may touch the folder
    before = snapshot(settings.data_dir, tmp_path / "library")

    code, printed = doctor()

    assert code == 0, printed  # nothing that counts failed; the server's state is unknown
    assert snapshot(settings.data_dir, tmp_path / "library") == before
    assert dump(settings.data_dir / "boardtape.db") == rows
    assert f"No server answers at http://127.0.0.1:{settings.server.port}" in printed
    checks = doctor_checks(settings)
    assert checks["jobs.worker"].status == checks["jobs.scheduler"].status == "unknown"
    assert checks["jobs.worker"].hint == (
        "Start it with `boardtape serve`, or check server.host and server.port."
    )


def test_doctor_creates_neither_a_database_nor_a_data_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    data = tmp_path / "nothing-yet"
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(data))
    monkeypatch.setenv("BOARDTAPE__SERVER__PORT", str(free_port()))
    code, printed = doctor()
    assert code == 1
    assert not data.exists()
    assert "does not exist yet" in printed and "Start `boardtape serve` once" in printed


def test_doctor_says_a_database_from_an_alpha_cannot_be_upgraded(settings: Settings):
    """0.1.0a3's database (revision 0010): no "newer" and no "run migrate" (#321)."""
    with sqlite3.connect(settings.data_dir / "boardtape.db") as conn:
        conn.execute("UPDATE alembic_version SET version_num = '0010'")
    conn.close()
    check = doctor_checks(settings)["database.migrations"]
    assert check.status == "fail"
    assert check.value is None
    assert check.message is not None
    assert check.message.startswith(
        "the database is at revision 0010, from an alpha of Boardtape, and an alpha's "
        "database cannot be upgraded"
    )
    assert check.hint == 'See "A database from an alpha" in docs/database.md.'


def test_an_integration_switched_off_is_listed_as_off_and_is_no_failure(
    server: Server, settings: Settings
):
    r = server.post(
        INSTANCES,
        json={
            "kind": "player",
            "plugin": "webhook",
            "name": "Synthetic Hook",
            "enabled": False,
            "config": {"url": "https://hooks.example.test/synthetic"},
            "secrets": {"secret": "synthetic-webhook-secret-for-7.2"},
        },
    )
    assert r.status_code == 201, r.text
    player = r.json()["id"]
    server.stop()

    code, printed = doctor()
    off = doctor_checks(settings)[f"plugin.{player}"]
    assert (off.status, off.counts, off.message) == ("off", False, "It is switched off.")
    assert code == 0, printed

    async def failing(db: AsyncSession) -> None:
        await db.execute(
            update(PluginInstance)
            .where(PluginInstance.id == player)
            .values(
                enabled=True,
                last_health={"status": "fail", "message": "The synthetic hook did not answer."},
                health_checked_at=dt.datetime(2026, 3, 1, 12, tzinfo=dt.UTC),
            )
        )

    in_db(settings, failing)
    code, printed = doctor()
    on = doctor_checks(settings)[f"plugin.{player}"]
    assert on.status == "fail" and on.counts
    assert on.message == "The synthetic hook did not answer. Last checked 2026-03-01T12:00:00Z."
    assert code == 1


def test_each_problem_has_its_own_message(
    server: Server, settings: Settings, tmp_path: Path, fake_tools: dict[str, str | None]
):
    """CFG-11: a missing tool, an unreachable library and an unavailable player differ."""
    library = a_library(server, tmp_path / "library")
    r = server.post(
        INSTANCES,
        json={
            "kind": "player",
            "plugin": "webhook",
            "name": "Synthetic Hook",
            "config": {"url": "https://hooks.example.test/synthetic"},
            "secrets": {"secret": "synthetic-webhook-secret-for-7.2"},
        },
    )
    assert r.status_code == 201, r.text
    player = r.json()["id"]
    server.stop()
    (tmp_path / "library" / ".boardtape-library").unlink()
    (tmp_path / "library").rmdir()
    fake_tools["ffmpeg"] = None

    async def unavailable(db: AsyncSession) -> None:
        await db.execute(
            update(PluginInstance)
            .where(PluginInstance.id == player)
            .values(
                last_health={"status": "fail", "message": "The synthetic hook did not answer."},
                health_checked_at=dt.datetime(2026, 3, 1, 12, tzinfo=dt.UTC),
            )
        )

    in_db(settings, unavailable)

    code, _ = doctor()
    checks = doctor_checks(settings)
    assert code == 1
    ffmpeg = checks["tool.ffmpeg"]
    assert ffmpeg.status == "fail"
    assert ffmpeg.message == "ffmpeg cannot be found or started: tools.ffmpeg is 'ffmpeg'."
    assert "set tools.ffmpeg (BOARDTAPE__TOOLS__FFMPEG)" in (ffmpeg.hint or "")
    reached = checks[f"library.{library['id']}"]
    assert reached.status == "fail"
    assert reached.message is not None and reached.message.startswith("It cannot be reached: ")
    assert "does not exist" in reached.message
    hook = checks[f"plugin.{player}"]
    assert hook.status == "fail"
    assert hook.message == "The synthetic hook did not answer. Last checked 2026-03-01T12:00:00Z."
    assert len({ffmpeg.message, reached.message, hook.message}) == 3
    assert checks["tool.ffprobe"].status == "ok"


def test_something_not_set_up_says_what_sets_it_up(settings: Settings):
    code, printed = doctor()
    checks = doctor_checks(settings)
    assert checks["storage.libraries"].hint == "Create one in Settings, Libraries."
    assert checks["plugins.no_player"].status == "off"
    assert checks["plugins.no_player"].hint == "Add one in Settings, Players."
    assert code == 0, printed


# ---------------------------------------------------------------- the text


def test_the_text_is_redacted_and_each_line_is_one_line():
    known = "not a real value, made up for the diagnostics test"
    REDACTOR.add(known)
    try:
        check = DiagnosticCheck.of(
            "plugin.1",
            "plugins",
            f"Synthetic\nFAIL     forged {known}",
            CheckStatus.FAIL,
            message=f"It said --password {known} and \x1b[2Jcleared the screen.",
        )
        report = build_report([check], dt.datetime(2026, 3, 1, 12, tzinfo=dt.UTC))
    finally:
        REDACTOR.discard(known)
    assert known not in report.model_dump_json()
    assert check.name == f"Synthetic\nFAIL     forged {REDACTED}"
    lines = report.text.splitlines()
    assert lines[:2] == ["Boardtape diagnostics, 2026-03-01T12:00:00Z", "Result: failed"]
    assert not any(line.startswith("FAIL") for line in lines)
    assert f"  FAIL     Synthetic\\nFAIL     forged {REDACTED}" in lines
    assert "\x1b" not in report.text and "\\x1b[2Jcleared" in report.text
    assert report.status == "fail" and not report.passed


# ---------------------------------------------------------------- the database


def test_the_database_s_kind_never_shows_its_password():
    check = database_kind("postgresql+psycopg://bt:synthetic-db-password-72@db.example.test/bt")
    assert check.value is not None
    assert check.value.startswith("PostgreSQL, postgresql+psycopg://")
    assert check.value.endswith("@db.example.test/bt")
    assert "synthetic-db-password-72" not in check.value


@pytest.mark.skipif(not PG_URL.startswith("postgresql"), reason="no Postgres test database")
def test_doctor_reads_a_postgresql_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(data))
    monkeypatch.setenv("BOARDTAPE__DATABASE__URL", PG_URL)
    monkeypatch.setenv("BOARDTAPE__SERVER__PORT", str(free_port()))
    settings_module.get_settings.cache_clear()
    settings = Settings(data_dir=data, database=DatabaseSettings(url=PG_URL))
    migrate.reset(settings)
    migrate.upgrade("head", settings)
    checks = doctor_checks(settings)
    assert checks["database.kind"].value is not None
    assert checks["database.kind"].value.startswith("PostgreSQL, ")
    assert checks["database.migrations"].status == "ok"
    assert checks["storage.libraries"].status == "warning"  # read, and there is none
