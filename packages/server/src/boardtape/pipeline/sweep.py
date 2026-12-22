# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The staging sweep: temporary files a crash left behind go, a running job's stay (PUB-10).

Every file Boardtape puts in a library, or in ``work_dir``, is staged first as
a hidden temp file beside its destination (``.<name>.<random>.<owner>.boardtape-tmp``,
:mod:`boardtape.storage.atomic`) and renamed into place. A kill in the middle
leaves the temp file. Its name says which job attempt made it: the worker runs
each attempt inside ``staging_as(lease.staging_tag)`` (ADR-0020), and the tag
names the attempt's lease (``boardtape.jobs.backend.staging_tag``).

``sweep_staging`` runs in three steps:

1. **Find** every temp file in each library held by a local storage driver
   (the driver checks the library's marker first, as for every write) and in
   ``work_dir``.
2. **Ask the jobs table** which of their leases still hold: the job is running
   or cancelling, the token whose tag the file carries is still its lease, and
   the lease has not expired. That is the condition that fences every job
   write (ADR-0002). Tokens are new on every lease, so a lease that is gone
   never holds again; and the question is asked after the files were found, so
   a lease taken after it was asked has no file in the list.
3. **Remove** the temp files whose lease is gone, at once; and those with no
   owner (made outside a job, or before this sweep existed) once they are older
   than ``UNOWNED_AFTER``. In a library, the driver then removes the folders
   they leave empty, as it does after a ``delete`` (issue 258): a write killed
   in a folder it had just made leaves that folder holding only its temp file.
   Folders in ``work_dir`` are left as they are.

It then removes the work directory (``work_dir/job-<id>``) of every job that
has finished or no longer exists. The worker removes it when a job finishes, but
not after a kill on a job's last attempt. Each is renamed aside while the job's
row is locked, so the job can't be retried and leased into it meanwhile, and
removed after the transaction ends. Working copies (``work_dir/media``) are not
touched: a performance's purge removes its recording's folder
(``boardtape.pipeline.trash``).

``StagingSweep`` runs it in the background: once when started, which is the
startup sweep; again ``AFTER_START`` later; then every ``RUN_EVERY``. The second
run is for the common case, a server killed and restarted within a lease: the
startup sweep still sees the killed attempts' leases as holding, and keeps their
files, but by the second run those leases have run out and the worker has taken
the jobs over. What is left for the timer is rarer (a second server process on
PostgreSQL, an attempt that lost its lease without a crash), and each run walks
every library's folders, which can wake a NAS's disks, so it runs seldom.
``create_app``'s lifespan starts it as its own step (``_start_staging_sweep``).
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import os
import re
import secrets
import shutil
import stat
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Protocol, cast, runtime_checkable

from sqlalchemy import Table, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import PluginError

from ..db.engine import immediate
from ..db.models import Job, Library
from ..jobs.backend import ACTIVE_STATUSES, DEFAULT_LEASE, LEASED_STATUSES, staging_tag
from ..jobs.worker import SYSTEM_CLOCK, Clock
from ..plugins.instances import InstanceUnavailable, PluginInstances
from ..storage.atomic import StagedFile, find_staged, remove_staged
from .storage import LibraryStorage, library_storage

__all__ = [
    "AFTER_START",
    "RUN_EVERY",
    "SWEEP_DIR",
    "UNOWNED_AFTER",
    "StagingSweep",
    "SweepResult",
    "live_tags",
    "sweep_staging",
]

log = logging.getLogger(__name__)

#: When ``StagingSweep`` runs the second time, after the startup sweep: once the
#: leases a killed server held have run out (``DEFAULT_LEASE``), with room for the
#: worker to take their jobs over.
AFTER_START: Final = 2 * DEFAULT_LEASE
#: How often ``StagingSweep`` runs after its second run.
RUN_EVERY: Final = dt.timedelta(hours=6)
#: How old a temp file with no owner must be before it goes.
UNOWNED_AFTER: Final = dt.timedelta(hours=1)
#: The folder in ``work_dir`` where job directories wait to be removed.
SWEEP_DIR: Final = ".boardtape-sweep"

_jobs = cast(Table, Job.__table__)
#: A staging tag: ``<job id>-<12 hex digits>``.
_TAG = re.compile(r"([0-9]+)-[0-9a-f]{12}")
_JOB_DIR = re.compile(r"job-([0-9]+)")


@runtime_checkable
class _Staging(Protocol):
    """A storage driver the sweep can clean: the local driver."""

    async def staged_files(self) -> list[StagedFile]: ...

    async def remove_staged(self, files: Iterable[StagedFile]) -> list[Path]: ...


@dataclass
class SweepResult:
    """What one sweep removed: temp files, and job work directories."""

    files: list[Path] = field(default_factory=list)
    job_dirs: list[Path] = field(default_factory=list)


def _job_of(owner: str | None) -> int | None:
    match = _TAG.fullmatch(owner) if owner else None
    return int(match.group(1)) if match else None


async def live_tags(engine: AsyncEngine, job_ids: Iterable[int], now: dt.datetime) -> set[str]:
    """The staging tags of the leases that hold at ``now`` among ``job_ids``' jobs."""
    ids = sorted(set(job_ids))
    live: set[str] = set()
    async with engine.connect() as conn:
        for start in range(0, len(ids), 500):
            rows = await conn.execute(
                select(_jobs.c.id, _jobs.c.lease_owner).where(
                    _jobs.c.id.in_(ids[start : start + 500]),
                    _jobs.c.status.in_(LEASED_STATUSES),
                    _jobs.c.lease_owner.is_not(None),
                    _jobs.c.lease_expires_at >= now,
                )
            )
            live.update(staging_tag(job_id, owner) for job_id, owner in rows.all())
    return live


@dataclass
class _Library:
    """A library whose storage driver the sweep can clean."""

    name: str
    storage: LibraryStorage
    driver: _Staging
    files: list[StagedFile] = field(default_factory=list)


async def _libraries(engine: AsyncEngine, instances: PluginInstances) -> list[_Library]:
    """Each library whose storage driver the sweep can clean."""
    found: list[_Library] = []
    seen: set[int] = set()
    async with AsyncSession(engine) as db:
        libraries = (await db.scalars(select(Library).order_by(Library.id))).all()
        for library in libraries:
            if library.storage_instance_id in seen:
                continue
            seen.add(library.storage_instance_id)
            try:
                storage = await library_storage(instances, db, library)
            except InstanceUnavailable as exc:
                log.debug("not sweeping library %r: %s", library.name, exc.message)
                continue
            except Exception as exc:  # a plugin that can't start does not stop the sweep
                log.warning("not sweeping library %r: %s", library.name, type(exc).__name__)
                continue
            if isinstance(storage.driver, _Staging):
                found.append(_Library(library.name, storage, storage.driver))
    return found


def _removable(files: Iterable[StagedFile], live: set[str], cutoff: float) -> list[StagedFile]:
    chosen = []
    for staged in files:
        if _job_of(staged.owner) is not None:
            if staged.owner not in live:
                chosen.append(staged)
        elif staged.mtime < cutoff:
            chosen.append(staged)
    return chosen


async def sweep_staging(
    engine: AsyncEngine,
    instances: PluginInstances,
    work_dir: Path,
    *,
    now: dt.datetime,
    unowned_after: dt.timedelta = UNOWNED_AFTER,
) -> SweepResult:
    """Remove the temp files and job directories dead jobs left; see the module docstring."""
    if now.tzinfo is None:
        raise ValueError("now must be an aware datetime")
    result = SweepResult()

    # 1. Find.
    libraries: list[_Library] = []
    for library in await _libraries(engine, instances):
        try:
            await library.storage.check_marker()
            library.files = await library.driver.staged_files()
        except PluginError as exc:  # unmounted, another library's share, unreadable
            log.info("not sweeping library %r: %s", library.name, exc.message)
        else:
            libraries.append(library)
    in_work_dir = await asyncio.to_thread(find_staged, work_dir)

    # 2. Ask the jobs table, now that every file is found.
    every = [f for library in libraries for f in library.files] + in_work_dir
    job_ids = {job_id for f in every if (job_id := _job_of(f.owner)) is not None}
    live = await live_tags(engine, job_ids, now) if job_ids else set()

    # 3. Remove.
    cutoff = time.time() - unowned_after.total_seconds()
    for library in libraries:
        chosen = _removable(library.files, live, cutoff)
        if not chosen:
            continue
        try:
            await library.storage.check_marker()
            result.files += await library.driver.remove_staged(chosen)
        except PluginError as exc:
            log.info("not sweeping library %r: %s", library.name, exc.message)
    chosen = _removable(in_work_dir, live, cutoff)
    if chosen:
        result.files += await asyncio.to_thread(remove_staged, work_dir, chosen)

    result.job_dirs = await _sweep_job_dirs(engine, work_dir)
    return result


# ---------------------------------------------------------------- job directories


def _job_dirs(work_dir: Path) -> dict[int, str]:
    """The job directories directly in ``work_dir``, by job id. Symlinks are not listed."""
    found: dict[int, str] = {}
    try:
        names = os.listdir(work_dir)
    except OSError:
        return found
    for name in names:
        match = _JOB_DIR.fullmatch(name)
        if match is None:
            continue
        try:
            mode = os.stat(work_dir / name, follow_symlinks=False).st_mode
        except OSError:
            continue
        if stat.S_ISDIR(mode):
            found[int(match.group(1))] = name
    return found


async def _active(engine: AsyncEngine, job_ids: Iterable[int]) -> set[int]:
    """Which of ``job_ids`` are queued, running or cancelling: they still need their directory."""
    ids = sorted(set(job_ids))
    active: set[int] = set()
    async with engine.connect() as conn:
        for start in range(0, len(ids), 500):
            rows = await conn.execute(
                select(_jobs.c.id).where(
                    _jobs.c.id.in_(ids[start : start + 500]),
                    _jobs.c.status.in_(ACTIVE_STATUSES),
                )
            )
            active.update(rows.scalars())
    return active


def _set_aside(work_dir: Path, name: str) -> Path | None:
    """Rename ``work_dir/name`` into ``SWEEP_DIR``; ``None`` if it is gone or no directory."""
    aside = work_dir / SWEEP_DIR
    with contextlib.suppress(FileExistsError):
        aside.mkdir(mode=0o700)
    try:
        if not stat.S_ISDIR(os.stat(work_dir / name, follow_symlinks=False).st_mode):
            return None
        target = aside / f"{name}-{secrets.token_hex(4)}"
        os.rename(work_dir / name, target)
    except FileNotFoundError:
        return None
    return target


async def _set_aside_if_dead(
    engine: AsyncEngine, work_dir: Path, job_id: int, name: str
) -> Path | None:
    """Rename a job's directory aside if, with its row locked, the job is not active."""
    async with engine.connect() as conn:
        await immediate(conn)
        async with conn.begin():
            status = (
                await conn.execute(
                    select(_jobs.c.status).where(_jobs.c.id == job_id).with_for_update()
                )
            ).scalar()
            if status in ACTIVE_STATUSES:
                return None
            # A rename is one quick system call: the lock is held for no longer.
            return _set_aside(work_dir, name)


def _clear_aside(work_dir: Path) -> None:
    aside = work_dir / SWEEP_DIR
    try:
        names = os.listdir(aside)
    except OSError:
        return
    for name in names:
        path = aside / name
        try:
            if stat.S_ISDIR(os.stat(path, follow_symlinks=False).st_mode):
                shutil.rmtree(path)
            else:
                path.unlink()
        except OSError as exc:
            log.debug("cannot remove %r: %s", str(path), exc)


async def _sweep_job_dirs(engine: AsyncEngine, work_dir: Path) -> list[Path]:
    """Remove the work directories of jobs that finished or are gone; return them."""
    dirs = await asyncio.to_thread(_job_dirs, work_dir)
    removed: list[Path] = []
    if dirs:
        active = await _active(engine, dirs)
        for job_id in sorted(set(dirs) - active):
            try:
                moved = await _set_aside_if_dead(engine, work_dir, job_id, dirs[job_id])
            except OSError as exc:
                log.debug("cannot set aside %r: %s", dirs[job_id], exc)
                continue
            if moved is not None:
                removed.append(work_dir / dirs[job_id])
    await asyncio.to_thread(_clear_aside, work_dir)  # also what an earlier sweep left
    return removed


# ---------------------------------------------------------------- the timer


class StagingSweep:
    """Runs ``sweep_staging`` once when started, again ``after_start`` later, then every ``every``.

    A failed run is logged and tried again at the next interval; it never
    stops the loop.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        instances: PluginInstances,
        work_dir: Path,
        *,
        clock: Clock = SYSTEM_CLOCK,
        after_start: dt.timedelta = AFTER_START,
        every: dt.timedelta = RUN_EVERY,
        unowned_after: dt.timedelta = UNOWNED_AFTER,
    ) -> None:
        if every <= dt.timedelta(0) or after_start <= dt.timedelta(0):
            raise ValueError("after_start and every must be positive")
        self._engine = engine
        self._instances = instances
        self._work_dir = work_dir
        self._clock = clock
        self._after_start = after_start
        self._every = every
        self._unowned_after = unowned_after
        self._task: asyncio.Task[None] | None = None
        self._started = False

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def run_once(self) -> SweepResult:
        """Sweep now; return what went."""
        result = await sweep_staging(
            self._engine,
            self._instances,
            self._work_dir,
            now=self._clock(),
            unowned_after=self._unowned_after,
        )
        if result.files or result.job_dirs:
            log.info(
                "Removed %d temporary files and %d job folders that stopped jobs left behind.",
                len(result.files),
                len(result.job_dirs),
            )
        return result

    async def start(self) -> None:
        """Start the loop in the background. Once only."""
        if self._started:
            raise RuntimeError("the staging sweep has already been started")
        self._started = True
        self._task = asyncio.create_task(self._loop(), name="boardtape-staging-sweep")

    async def stop(self) -> None:
        """Stop the loop; a sweep in progress is cancelled, and the next start runs again."""
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def _loop(self) -> None:
        wait = self._after_start
        while True:
            try:
                await self.run_once()
            except Exception:
                log.exception("The staging sweep failed; trying again later.")
            await self._clock.sleep(wait.total_seconds())
            wait = self._every
