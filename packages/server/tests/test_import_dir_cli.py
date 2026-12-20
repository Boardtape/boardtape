# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``boardtape import-dir`` in a native directory (PRD-0001 CLI-6, IMP-1 to IMP-5).

The command runs as an operator would run it on a native install: a SQLite
database migrated by ``boardtape migrate``, a library, and an import root in a
temporary folder with synthetic ``.m4a`` files. The check for a running
server is replaced: tests never use the network.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from typer.testing import CliRunner

from boardtape.cli import app
from boardtape.cli import import_dir as command
from boardtape.config import Settings, get_settings
from boardtape.db.engine import create_engine
from boardtape.db.models import Job, Library, PluginInstance, PluginKind
from boardtape.pipeline.core import IMPORT_FILE
from boardtape_sdk.testing import synthetic_m4a

CLOSING = "Synthetic Channel/Synthetic Artist - Closing Set [SyntheticI1].m4a"
SUNRISE = "Sunrise Session [SyntheticI2].m4a"
SERVE_LINE = "The jobs run in the `boardtape serve` process (stand-in)."


def run(*args: str):
    return CliRunner().invoke(app, list(args))


def _file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(synthetic_m4a(3000))


@pytest.fixture
def imports(tmp_path: Path) -> Path:
    root = tmp_path / "import"
    _file(root / CLOSING)
    _file(root / SUNRISE)
    (root / "cover.jpg").write_bytes(b"synthetic")
    _file(root / "Untitled Mix.m4a")
    return root


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[Settings]:
    """The check for a running server, replaced; the settings it was asked with."""
    asked: list[Settings] = []

    def status(settings: Settings) -> str:
        asked.append(settings)
        return SERVE_LINE

    monkeypatch.setattr(command, "serve_status", status)
    return asked


@pytest.fixture
def instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, imports: Path, served: list[Settings]
) -> int:
    """A migrated native instance with one library, and ``imports`` as its import root."""
    monkeypatch.setenv("BOARDTAPE__DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BOARDTAPE__IMPORTS__ROOTS", json.dumps([str(imports)]))
    assert run("migrate").exit_code == 0
    return asyncio.run(_library(f"sqlite+aiosqlite:///{tmp_path / 'data' / 'boardtape.db'}"))


async def _library(url: str) -> int:
    engine = create_engine(url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            storage = PluginInstance(
                kind=PluginKind.STORAGE, plugin="local", name="Synthetic Folder",
                config={"root": "/synthetic/library"},
            )  # fmt: skip
            db.add(storage)
            await db.flush()
            library = Library(name="Synthetic Sets", storage_instance_id=storage.id)
            db.add(library)
            await db.commit()
            return library.id
    finally:
        await engine.dispose()


def _jobs(tmp_path: Path) -> list[Any]:
    async def read() -> list[Any]:
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'data' / 'boardtape.db'}")
        try:
            async with AsyncSession(engine) as db:
                return list((await db.execute(select(Job.id, Job.kind).order_by(Job.id))).all())
        finally:
            await engine.dispose()

    return asyncio.run(read())


def test_a_dry_run_reports_and_queues_nothing(instance: int, imports: Path, tmp_path: Path):
    result = run("import-dir", str(imports), "--library", str(instance), "--dry-run")
    assert result.exit_code == 0, result.output
    out = result.output
    assert f"Import root {imports}, folder {imports}" in out
    assert "Would import 2 files:" in out
    assert (
        f'  {CLOSING}: a new performance, "Synthetic Artist - Closing Set" by Synthetic Channel'
        in out
    )
    assert f'  {SUNRISE}: a new performance, "Sunrise Session" (youtube SyntheticI2)' in out
    assert "Skipping 2 files:" in out
    assert "  cover.jpg: Not an .m4a file." in out
    assert "  Untitled Mix.m4a: Its name carries no source identifier" in out
    assert "Dry run: nothing was queued." in out
    assert _jobs(tmp_path) == []


def test_a_real_run_queues_one_job_per_file_then_nothing(
    instance: int, imports: Path, tmp_path: Path, served: list[Settings]
):
    result = run("import-dir", str(imports), "--library", "Synthetic Sets")
    assert result.exit_code == 0, result.output
    jobs = _jobs(tmp_path)
    assert [kind for _, kind in jobs] == [IMPORT_FILE, IMPORT_FILE]
    assert "Importing 2 files:" in result.output
    assert "Queued 2 jobs:" in result.output
    for job_id, _ in jobs:
        assert f"  job {job_id}: " in result.output
    assert SERVE_LINE in result.output and len(served) == 1

    again = run("import-dir", str(imports), "--library", str(instance))
    assert again.exit_code == 0, again.output  # IMP-5: nothing to queue is a success
    assert "Importing no files." in again.output
    assert (
        f"  {SUNRISE}: It is in the library already, and its jobs are still queued" in again.output
    )
    assert "Nothing to queue." in again.output
    assert _jobs(tmp_path) == jobs


def test_a_folder_inside_the_root_imports_only_that_folder(
    instance: int, imports: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(imports)
    result = run("import-dir", "Synthetic Channel", "--library", str(instance))
    assert result.exit_code == 0, result.output
    assert "Importing 1 file:" in result.output
    assert len(_jobs(tmp_path)) == 1


@pytest.mark.parametrize("where", ["outside", "above"])
def test_a_folder_outside_the_roots_is_refused(
    instance: int, imports: Path, tmp_path: Path, where: str
):
    directory = tmp_path / "elsewhere" if where == "outside" else imports / ".."
    result = run("import-dir", str(directory), "--library", str(instance))
    assert result.exit_code == 1
    assert "is not inside an import root" in result.output
    assert f"Import from one of: {imports}." in result.output
    assert _jobs(tmp_path) == []


def test_a_folder_reached_through_a_link_is_refused(instance: int, imports: Path, tmp_path: Path):
    outside = tmp_path / "outside"
    _file(outside / "Leak [SyntheticL1].m4a")
    (imports / "Linked").symlink_to(outside, target_is_directory=True)
    result = run("import-dir", str(imports / "Linked"), "--library", str(instance))
    assert result.exit_code == 1
    assert "symbolic link" in result.output
    assert _jobs(tmp_path) == []


def test_without_import_roots_the_command_says_which_setting(
    instance: int, imports: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("BOARDTAPE__IMPORTS__ROOTS")
    get_settings.cache_clear()
    result = run("import-dir", str(imports), "--library", str(instance))
    assert result.exit_code == 1
    assert "No import root is set up" in result.output
    assert "BOARDTAPE__IMPORTS__ROOTS" in result.output


def test_an_unknown_library_is_refused(instance: int, imports: Path, tmp_path: Path):
    result = run("import-dir", str(imports), "--library", "No Such Library")
    assert result.exit_code == 1
    assert "there is no library 'No Such Library'" in result.output
    assert _jobs(tmp_path) == []


def test_a_job_that_cannot_be_queued_fails_the_command_after_the_others(
    instance: int, imports: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from boardtape.jobs import DatabaseJobBackend

    real = DatabaseJobBackend.enqueue

    async def refuse_sunrise(self: DatabaseJobBackend, spec: Any) -> Any:
        if spec.payload.get("path") == SUNRISE:
            raise RuntimeError("synthetic refusal")
        return await real(self, spec)

    monkeypatch.setattr(DatabaseJobBackend, "enqueue", refuse_sunrise)
    result = run("import-dir", str(imports), "--library", str(instance))
    assert result.exit_code == 1
    assert "Queued 1 job:" in result.output
    assert f"error: {SUNRISE}: It could not be queued: RuntimeError" in result.output
    assert len(_jobs(tmp_path)) == 1


def test_import_dir_is_listed_in_help():
    result = run("--help")
    assert result.exit_code == 0
    assert "import-dir" in result.output


# ---------------------------------------------------------------- the server check


def test_the_server_check_cannot_tell_on_port_zero():
    settings = Settings(server={"port": 0})  # type: ignore[arg-type]
    assert "cannot be told" in command.serve_status(settings)


class _Answer:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> _Answer:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, limit: int) -> bytes:
        return self.body[:limit]


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (b'{"status": "ok", "worker": "running"}', "One is running at http://127.0.0.1:8000"),
        (b'{"status": "degraded", "worker": "stopped"}', "but its worker is stopped"),
        (b"<html></html>", "None answered"),
        (OSError("connection refused"), "None answered at http://127.0.0.1:8000"),
    ],
)
def test_the_server_check_asks_this_machine_only(
    monkeypatch: pytest.MonkeyPatch, answer: bytes | OSError, says: str
):
    asked: list[str] = []

    def urlopen(url: str, timeout: float) -> _Answer:
        asked.append(url)
        if isinstance(answer, OSError):
            raise answer
        return _Answer(answer)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    status = command.serve_status(Settings(server={"host": "0.0.0.0"}))  # type: ignore[arg-type]
    assert status.startswith("The jobs run in the `boardtape serve` process")
    assert says in status
    assert asked == ["http://127.0.0.1:8000/api/v1/system/health"]


def test_nothing_was_written_by_a_refusal(instance: int, tmp_path: Path):
    async def count() -> int:
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'data' / 'boardtape.db'}")
        try:
            async with AsyncSession(engine) as db:
                return int(await db.scalar(select(func.count()).select_from(Library)) or 0)
        finally:
            await engine.dispose()

    assert run("import-dir", str(tmp_path), "--library", str(instance)).exit_code == 1
    assert asyncio.run(count()) == 1
