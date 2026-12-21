# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What the diagnostics report looks at (CFG-10, CFG-11), for the server and ``doctor`` alike.

``collect`` makes every check from a ``Sources``: the settings, an engine on
the database (or the reason there is none), the plugin instances, and the
worker's and the scheduler's state as a ``Runtime``. The server passes its own
(``api.v1.system``); ``doctor``, a process of its own, opens its own and reads
the runtime from the running server's health route (``cli.doctor``).

**It changes nothing.** It reads rows, files and versions: no settings, no
migration, no job, no download, and no health check of a plugin, whose last
result is read from the database instead. It contacts nothing: the tools are
asked for their versions, and a library's storage is asked for its marker.

**Messages that differ** (CFG-11): a missing tool, an unreachable library, an
unavailable sidecar and an unavailable player each say what they are. The last
two are the plugins' own health messages. Something not set up says what sets
it up: the setting, or the place in Settings.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import os
import platform
import re
import shutil
import signal
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import PluginError

from .. import __version__
from ..config import Settings
from ..db.engine import display_url
from ..db.models import Library, PluginInstance, PluginKind
from ..errors import BoardtapeError
from ..plugins.instances import InstanceState, PluginInstances
from .report import CheckStatus, DiagnosticCheck, DiagnosticsReport, build_report

__all__ = [
    "LOW_SPACE_BYTES",
    "Database",
    "Runtime",
    "Sources",
    "collect",
    "database_kind",
    "database_status",
]

#: Below this much free space, a disk is a warning.
LOW_SPACE_BYTES: Final = 1024**3
#: Seconds ffmpeg and ffprobe have to print their version.
TOOL_TIMEOUT: Final = 10.0

_TOOL_VERSION = re.compile(r"version\s+(\S{1,64})")
_HEALTH_STATUS: Final = {
    "ok": CheckStatus.OK,
    "warn": CheckStatus.WARNING,
    "fail": CheckStatus.FAIL,
}


@dataclass(frozen=True)
class Runtime:
    """The worker's and the scheduler's state, as the health route words them.

    None for one that cannot be told; ``reason`` then says why, and ``hint``
    what to do.
    """

    worker: str | None
    scheduler: str | None
    reason: str | None = None
    hint: str | None = None


@dataclass(frozen=True)
class Database:
    """The database as found: an engine on it at this version's schema, or why there is none.

    ``status`` is the migration check; ``engine`` is None unless it passed,
    since the tables may not be what this version reads.
    """

    kind: DiagnosticCheck
    status: DiagnosticCheck
    engine: AsyncEngine | None


@dataclass(frozen=True)
class Sources:
    settings: Settings
    database: Database
    instances: PluginInstances | None
    runtime: Runtime
    #: The time, aware. Tests pass a fixed one.
    clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC)
    #: How a program's version is read: ``(argv) -> printed text or None``.
    run_version: Callable[[list[str]], Awaitable[str | None]] | None = None


async def collect(sources: Sources) -> DiagnosticsReport:
    """Every check, as one report."""
    from ..builtin.source_youtube.runner import find_ytdlp
    from ..builtin.source_youtube.versions import check_versions

    run_version = sources.run_version or _printed
    settings = sources.settings
    instances_rows: list[PluginInstance] = []
    libraries: list[Library] = []
    engine = sources.database.engine
    if engine is not None:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            instances_rows = list(
                await db.scalars(select(PluginInstance).order_by(PluginInstance.id))
            )
            libraries = list(await db.scalars(select(Library).order_by(Library.id)))
    youtube_on = any(
        row.kind == PluginKind.SOURCE and row.plugin == "youtube" and row.enabled
        for row in instances_rows
    )
    tools, youtube = await asyncio.gather(
        asyncio.gather(
            _tool("ffmpeg", "tools.ffmpeg", settings.tools.ffmpeg, run_version),
            _tool("ffprobe", "tools.ffprobe", settings.tools.ffprobe, run_version),
        ),
        check_versions(find_ytdlp()),
    )
    checks = [*_versions(), *tools]
    for component in youtube:
        status = _HEALTH_STATUS.get(component.status, CheckStatus.UNKNOWN)
        if not youtube_on and status == CheckStatus.FAIL:
            status = CheckStatus.WARNING  # nothing uses it now
        checks.append(
            DiagnosticCheck.of(
                f"tool.{component.id}",
                "tools",
                component.name,
                status,
                component.version,
                component.message,
                component.hint,
                counts=youtube_on,
            )
        )
    checks += [sources.database.kind, sources.database.status]
    checks.append(_data_dir(settings.data_dir))
    checks += await _libraries(sources, libraries, instances_rows)
    checks += _runtime(sources.runtime)
    checks += await _plugins(sources, instances_rows)
    return build_report(checks, sources.clock())


# ---------------------------------------------------------------- versions and tools


def _versions() -> list[DiagnosticCheck]:
    from boardtape_sdk import __version__ as sdk_version

    return [
        DiagnosticCheck.of(
            "version.boardtape", "versions", "Boardtape", CheckStatus.OK, __version__
        ),
        DiagnosticCheck.of("version.sdk", "versions", "Boardtape SDK", CheckStatus.OK, sdk_version),
        DiagnosticCheck.of(
            "version.python", "versions", "Python", CheckStatus.OK, platform.python_version()
        ),
    ]


async def _tool(
    name: str,
    setting: str,
    command: str,
    run_version: Callable[[list[str]], Awaitable[str | None]],
) -> DiagnosticCheck:
    variable = "BOARDTAPE__" + setting.upper().replace(".", "__")
    printed = await run_version([command, "-version"])
    match = _TOOL_VERSION.search(printed or "")
    if printed is None or match is None:
        return DiagnosticCheck.of(
            f"tool.{name}",
            "tools",
            name,
            CheckStatus.FAIL,
            command,
            f"{name} cannot be found or started: {setting} is {command!r}.",
            f"Install FFmpeg, or set {setting} ({variable}) to the name or the full path of "
            f"the {name} to use.",
        )
    return DiagnosticCheck.of(f"tool.{name}", "tools", name, CheckStatus.OK, match.group(1))


async def _printed(argv: list[str]) -> str | None:
    """What ``argv`` prints on standard output; None if it cannot start, fails or is too slow."""
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return None
    try:
        async with asyncio.timeout(TOOL_TIMEOUT):
            stdout, _ = await process.communicate()
    except TimeoutError:
        return None
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            await process.wait()
    if process.returncode != 0:
        return None
    return stdout.decode("utf-8", "replace")[:4096]


# ---------------------------------------------------------------- the database


def database_kind(url: str) -> DiagnosticCheck:
    """Which database, and where: never its password (``display_url``)."""
    from sqlalchemy.engine import make_url

    from ..db.engine import sqlite_file

    backend = make_url(url).get_backend_name()
    kind = {"sqlite": "SQLite", "postgresql": "PostgreSQL"}.get(backend, backend)
    file = sqlite_file(url)
    where = str(file.absolute()) if file is not None else display_url(url)
    return DiagnosticCheck.of(
        "database.kind", "database", "Kind", CheckStatus.OK, f"{kind}, {where}"
    )


async def database_status(url: str, *, may_create: bool) -> tuple[DiagnosticCheck, bool]:
    """The migration state, and whether the database is at this version's schema.

    ``may_create`` False (``doctor``): a SQLite file that does not exist is
    reported, not created.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from ..cli.common import first_line
    from ..db import migrate
    from ..db.engine import sqlite_file

    def check(
        status: CheckStatus, value: str | None, message: str | None = None, hint: str | None = None
    ) -> DiagnosticCheck:
        return DiagnosticCheck.of(
            "database.migrations", "database", "Migrations", status, value, message, hint
        )

    file = sqlite_file(url)
    if not may_create and file is not None and not file.is_file():
        return (
            check(
                CheckStatus.FAIL,
                None,
                f"The database file {file} does not exist yet.",
                "Start `boardtape serve` once, which creates it, or check database.url "
                "(BOARDTAPE__DATABASE__URL).",
            ),
            False,
        )
    try:
        current, head = await migrate.status_async(url)
    except migrate.MigrationError as exc:
        return check(CheckStatus.FAIL, None, exc.message, exc.hint), False
    except (SQLAlchemyError, OSError) as exc:
        orig = getattr(exc, "orig", None)
        detail = first_line(str(orig if orig is not None else exc)) or type(exc).__name__
        return (
            check(
                CheckStatus.FAIL,
                None,
                f"The database cannot be opened: {detail}",
                "Check database.url (BOARDTAPE__DATABASE__URL), and that the database is running.",
            ),
            False,
        )
    if current != head:
        return (
            check(
                CheckStatus.FAIL,
                f"at {current}",
                f"The database is at revision {current}; this version needs {head}.",
                "Run `boardtape migrate`, or start `boardtape serve`, which migrates SQLite.",
            ),
            False,
        )
    return check(CheckStatus.OK, f"at {current}, this version's"), True


# ---------------------------------------------------------------- storage


def _size(n: int) -> str:
    value = float(n)
    for unit in ("bytes", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")


def _space(path: Path) -> tuple[str | None, bool]:
    """``"x free of y"`` at ``path``, and whether that is low; None if it cannot be read."""
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None, False
    return f"{_size(usage.free)} free of {_size(usage.total)}", usage.free < LOW_SPACE_BYTES


def _data_dir(path: Path) -> DiagnosticCheck:
    name, check_id = "Data directory", "storage.data_dir"
    where = str(path)
    if not path.is_dir():
        return DiagnosticCheck.of(
            check_id,
            "storage",
            name,
            CheckStatus.FAIL,
            where,
            "It does not exist, or is not a directory.",
            "Start `boardtape serve` once, which creates it, or check data_dir "
            "(BOARDTAPE__DATA_DIR).",
        )
    space, low = _space(path)
    value = f"{where}, {space}" if space else where
    if not os.access(path, os.W_OK | os.X_OK):
        return DiagnosticCheck.of(
            check_id,
            "storage",
            name,
            CheckStatus.FAIL,
            value,
            "Boardtape cannot write to it.",
            "Give the user Boardtape runs as write access to it (PUID and PGID in Docker).",
        )
    if low:
        return DiagnosticCheck.of(
            check_id,
            "storage",
            name,
            CheckStatus.WARNING,
            value,
            "It is nearly full.",
            "Free some space: the database, the job's work files and backups are kept here.",
        )
    return DiagnosticCheck.of(check_id, "storage", name, CheckStatus.OK, value)


async def _libraries(
    sources: Sources, libraries: list[Library], rows: list[PluginInstance]
) -> list[DiagnosticCheck]:
    if sources.database.engine is None:
        return [_not_read("storage.libraries", "storage", "Libraries")]
    if not libraries:
        return [
            DiagnosticCheck.of(
                "storage.libraries",
                "storage",
                "Libraries",
                CheckStatus.WARNING,
                None,
                "There is no library yet, so nothing can be published.",
                "Create one in Settings, Libraries.",
            )
        ]
    by_id = {row.id: row for row in rows}
    return [
        await _library(sources, library, by_id.get(library.storage_instance_id))
        for library in libraries
    ]


async def _library(
    sources: Sources, library: Library, row: PluginInstance | None
) -> DiagnosticCheck:
    from ..pipeline.storage import LibraryStorage
    from ..plugins.instances import InstanceUnavailable

    check_id, name = f"library.{library.id}", f"Library {library.name}"
    instances, engine = sources.instances, sources.database.engine
    if instances is None or engine is None or row is None:
        return _not_read(check_id, "storage", name)
    where = f"on {row.name}"
    try:
        async with AsyncSession(engine, expire_on_commit=False) as db:
            driver = await instances.get(db, row, allow_disabled=True)
        storage = LibraryStorage(driver)  # type: ignore[arg-type]
        await storage.check_marker()
    except InstanceUnavailable as exc:
        return DiagnosticCheck.of(
            check_id,
            "storage",
            name,
            CheckStatus.FAIL,
            where,
            f"Its storage cannot be used: {exc.message}",
            exc.hint,
        )
    except (BoardtapeError, PluginError) as exc:  # no marker, another's, or no folder at all
        return DiagnosticCheck.of(
            check_id,
            "storage",
            name,
            CheckStatus.FAIL,
            where,
            f"It cannot be reached: {exc.message}",
            exc.hint,
        )
    except Exception as exc:  # a third-party driver's own failure
        return DiagnosticCheck.of(
            check_id,
            "storage",
            name,
            CheckStatus.FAIL,
            where,
            f"Its storage did not answer: {type(exc).__name__}.",
            "Check the storage instance's settings in Settings, Plugins, and the server's log.",
        )
    root = storage.local_root()
    usage = await asyncio.to_thread(storage.space)
    space = f"{_size(usage.free)} free of {_size(usage.total)}" if usage is not None else None
    low = usage is not None and usage.free < LOW_SPACE_BYTES
    value = f"{where}, {root}, {space}" if space else where
    if low:
        return DiagnosticCheck.of(
            check_id,
            "storage",
            name,
            CheckStatus.WARNING,
            value,
            "Its disk is nearly full.",
            "Free some space, or move the library to a larger disk.",
        )
    message = None
    if root is None:
        message = "Its storage does not say how much space is free."
    elif space is None:
        message = "Its free space cannot be read."
    return DiagnosticCheck.of(check_id, "storage", name, CheckStatus.OK, value, message)


def _not_read(check_id: str, group: str, name: str) -> DiagnosticCheck:
    return DiagnosticCheck.of(
        check_id,
        group,
        name,
        CheckStatus.UNKNOWN,
        None,
        "Not checked, because the database cannot be read: see Migrations, above.",
        None,
    )


# ---------------------------------------------------------------- worker and scheduler


def _runtime(runtime: Runtime) -> list[DiagnosticCheck]:
    checks = []
    for check_id, name, state in (
        ("jobs.worker", "Worker", runtime.worker),
        ("jobs.scheduler", "Scheduler", runtime.scheduler),
    ):
        if state is None:
            checks.append(
                DiagnosticCheck.of(
                    check_id, "jobs", name, CheckStatus.UNKNOWN, None, runtime.reason, runtime.hint
                )
            )
        elif state == "running":
            checks.append(DiagnosticCheck.of(check_id, "jobs", name, CheckStatus.OK, state))
        elif state == "late":
            checks.append(
                DiagnosticCheck.of(
                    check_id,
                    "jobs",
                    name,
                    CheckStatus.WARNING,
                    state,
                    "It has not finished a tick for three of its intervals.",
                    "Check the server's log for the scheduler's errors.",
                )
            )
        else:
            checks.append(
                DiagnosticCheck.of(
                    check_id,
                    "jobs",
                    name,
                    CheckStatus.FAIL,
                    state,
                    f"The {name.lower()} is {state}, so jobs do not run.",
                    "Restart Boardtape, and check the server's log if it stops again.",
                )
            )
    return checks


# ---------------------------------------------------------------- plugin instances

#: The kinds that need an instance to be used, and where one is added.
_ADD_ONE: Final = {
    PluginKind.SOURCE: ("source", "Settings, Sources"),
    PluginKind.PLAYER: ("player", "Settings, Players"),
}


async def _plugins(sources: Sources, rows: list[PluginInstance]) -> list[DiagnosticCheck]:
    if sources.database.engine is None:
        return [_not_read("plugins.instances", "plugins", "Plugin instances")]
    checks: list[DiagnosticCheck] = []
    for row in rows:
        checks.append(await _instance(sources, row))
    for kind, (noun, where) in _ADD_ONE.items():
        if not any(row.kind == kind for row in rows):
            checks.append(
                DiagnosticCheck.of(
                    f"plugins.no_{kind}",
                    "plugins",
                    f"{noun.capitalize()}s",
                    CheckStatus.OFF,
                    None,
                    f"There is no {noun}.",
                    f"Add one in {where}.",
                )
            )
    if sources.instances is not None:
        for kind, failed in sources.instances.failed():
            checks.append(
                DiagnosticCheck.of(
                    f"plugin.failed.{kind or 'unknown'}.{failed.name}",
                    "plugins",
                    f"Plugin {failed.name}",
                    CheckStatus.WARNING,
                    kind,
                    f"It failed to load: {failed.error}",
                    "Settings, Plugins, shows why. Fix or reinstall the plugin, then restart.",
                    counts=False,
                )
            )
    return checks


async def _instance(sources: Sources, row: PluginInstance) -> DiagnosticCheck:
    check_id, name = f"plugin.{row.id}", f"{row.name}"
    value = f"{row.kind} {row.plugin}"
    if not row.enabled:
        return DiagnosticCheck.of(
            check_id,
            "plugins",
            name,
            CheckStatus.OFF,
            value,
            "It is switched off.",
            "Enable it in Settings, Plugins, to use it.",
            counts=False,
        )
    if sources.instances is not None and sources.database.engine is not None:
        async with AsyncSession(sources.database.engine, expire_on_commit=False) as db:
            state = await sources.instances.check(db, row)
        if state.state not in (InstanceState.READY, InstanceState.DISABLED):
            return DiagnosticCheck.of(
                check_id, "plugins", name, CheckStatus.FAIL, value, state.message, state.hint
            )
    health = row.last_health or {}
    status = _HEALTH_STATUS.get(str(health.get("status")))
    if status is None or row.health_checked_at is None:
        return DiagnosticCheck.of(
            check_id,
            "plugins",
            name,
            CheckStatus.UNKNOWN,
            value,
            "It has not been checked yet.",
            "Check it in Settings, Plugins.",
        )
    when = row.health_checked_at.astimezone(dt.UTC).isoformat(timespec="seconds")
    message = health.get("message") if isinstance(health.get("message"), str) else None
    hint = health.get("hint") if isinstance(health.get("hint"), str) else None
    checked = f"Last checked {when.replace('+00:00', 'Z')}."
    return DiagnosticCheck.of(
        check_id,
        "plugins",
        name,
        status,
        value,
        f"{message} {checked}" if message else checked,
        hint,
    )
