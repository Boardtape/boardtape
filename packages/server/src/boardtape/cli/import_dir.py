# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""``boardtape import-dir``: queue a local import from an import root (CLI-6, IMP-1 to IMP-5).

``DIRECTORY`` must be inside one of the import roots that ``imports.roots``
names; anything outside them is refused. The command prints what the import
does with each file (IMP-2), then, without ``--dry-run``, queues one job per
accepted file and prints their ids. It never runs the jobs: they run in the
``boardtape serve`` process, which this command says, with whether a server
answers at the configured address.

Exit codes: 0 when queueing succeeded, including when there was nothing to
queue, and after a dry run; 1 when the root or the library is invalid, the
scan failed, or any job could not be queued, after printing the ones that
were.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from .common import (
    check_sqlite_dir,
    database_failure,
    fail,
    load_settings,
    require_current_schema,
)

if TYPE_CHECKING:
    from ..config import Settings
    from ..pipeline.import_dir import Report

#: How long the check for a running server waits for it to answer.
SERVE_CHECK_TIMEOUT = 1.0


def import_dir(
    directory: Annotated[
        Path,
        typer.Argument(
            help="The folder to import from: an import root, or a folder inside one.",
            show_default=False,
        ),
    ],
    library: Annotated[
        str,
        typer.Option("--library", help="The library to import into: its id or its name."),
    ],
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Only say what would be imported and skipped."),
    ] = False,
) -> None:
    """Import the .m4a files in a folder of an import root into a library."""
    import asyncio

    from sqlalchemy.exc import SQLAlchemyError

    from ..db.engine import display_url
    from ..errors import BoardtapeError
    from ..pipeline.import_dir import resolve_directory

    settings = load_settings()
    try:
        root, inside = resolve_directory(settings.imports.roots, directory)
    except BoardtapeError as exc:
        fail(f"{exc.message} {exc.hint}" if exc.hint else exc.message)
    where = display_url(settings.database_url)
    check_sqlite_dir(settings)
    require_current_schema(settings, where)
    try:
        outcome = asyncio.run(_run(settings, library, root, str(inside), dry_run=dry_run))
    except BoardtapeError as exc:
        fail(f"{exc.message} {exc.hint}" if exc.hint else exc.message)
    except SQLAlchemyError as exc:
        database_failure(where, exc)
    except OSError as exc:
        database_failure(where, exc)
    if isinstance(outcome, str):
        fail(outcome)
    report, queued, failed = outcome
    _print_report(report, dry_run=dry_run)
    if dry_run:
        typer.echo("Dry run: nothing was queued.")
        return
    if queued:
        typer.echo(f"Queued {_count(len(queued), 'job')}:")
        for path, performance_id, job_id in queued:
            typer.echo(f"  job {job_id}: {path} (performance {performance_id})")
    else:
        typer.echo("Nothing to queue.")
    if queued:
        typer.echo(serve_status(settings))
    for path, message in failed:
        typer.echo(f"error: {path}: {message}", err=True)
    if failed:
        raise typer.Exit(1)


async def _run(
    settings: Settings, library: str, root: Path, inside: str, *, dry_run: bool
) -> str | tuple[Report, list[tuple[str, int, int]], list[tuple[str, str]]]:
    """The scan, or the import, on an engine of its own; a string says what was wrong."""
    from sqlalchemy import pool, select
    from sqlalchemy.ext.asyncio import AsyncSession

    from ..db.engine import create_engine
    from ..db.models import Library
    from ..jobs import DatabaseJobBackend
    from ..pipeline.import_dir import queue_import, scan

    engine = create_engine(settings.database_url, poolclass=pool.NullPool)
    try:
        async with AsyncSession(engine) as db:
            wanted = library.strip()
            found = None
            if wanted.isdigit():
                found = await db.get(Library, int(wanted))
            if found is None:
                found = await db.scalar(select(Library).where(Library.name == wanted))
            if found is None:
                return f"there is no library {wanted!r} (give its id or its exact name)"
            library_id = found.id
        if dry_run:
            return await scan(engine, library_id, root, inside), [], []
        result = await queue_import(engine, DatabaseJobBackend(engine), library_id, root, inside)
        queued = [(q.path, q.performance_id, q.job_id) for q in result.queued]
        failed = [(f.path, f.message) for f in result.failed]
        return result.report, queued, failed
    finally:
        await engine.dispose()


def _count(n: int, noun: str) -> str:
    return f"1 {noun}" if n == 1 else f"{n} {noun}s"


def _print_report(report: Report, *, dry_run: bool) -> None:
    folder = report.root / report.directory if report.directory.parts else report.root
    typer.echo(f"Import root {report.root}, folder {folder}")
    verb = "Would import" if dry_run else "Importing"
    if report.accepted:
        typer.echo(f"{verb} {_count(len(report.accepted), 'file')}:")
        for item in report.accepted:
            title = f'"{item.title}"' if item.title else "an untitled performance"
            by = f" by {item.performer}" if item.performer else ""
            typer.echo(
                f"  {item.path}: a new performance, {title}{by} ({item.source} {item.source_id})"
            )
    else:
        typer.echo(f"{verb} no files.")
    if report.skipped:
        typer.echo(f"Skipping {_count(len(report.skipped), 'file')}:")
        for skipped in report.skipped:
            which = (
                f" (performance {skipped.performance_id})"
                if skipped.performance_id is not None
                else ""
            )
            typer.echo(f"  {skipped.path}: {skipped.message}{which}")


def _loopback(host: str) -> str:
    if host in ("", "0.0.0.0"):
        return "127.0.0.1"
    if host == "::":
        return "[::1]"
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def serve_status(settings: Settings) -> str:
    """Where the jobs run, and whether a ``boardtape serve`` answers at the configured address.

    Asks ``/api/v1/system/health`` on this machine, at ``server.host`` and
    ``server.port``, for at most ``SERVE_CHECK_TIMEOUT`` seconds. It contacts
    nothing else. A server that answers is Boardtape's only if it says so.
    """
    import urllib.error
    import urllib.request

    lead = "The jobs run in the `boardtape serve` process, not in this command."
    if settings.server.port == 0:
        return f"{lead} server.port is 0, so whether it is running cannot be told."
    address = f"http://{_loopback(settings.server.host)}:{settings.server.port}"
    try:
        with urllib.request.urlopen(  # http to this machine only
            f"{address}/api/v1/system/health", timeout=SERVE_CHECK_TIMEOUT
        ) as answer:
            health = json.loads(answer.read(64 * 1024))
    except (urllib.error.URLError, OSError, ValueError):
        return f"{lead} None answered at {address}: the jobs wait until it starts."
    worker = health.get("worker") if isinstance(health, dict) else None
    if worker == "running":
        return f"{lead} One is running at {address}, and its worker will start them."
    if isinstance(worker, str):
        return f"{lead} One answers at {address}, but its worker is {worker}."
    return f"{lead} Something answers at {address}, but it does not look like Boardtape."
