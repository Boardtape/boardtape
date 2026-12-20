# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Local import: ``.m4a`` files in an import root become performances (PRD-0001 9.13).

**Import roots** are the directories ``imports.roots`` names (IMP-1). A scan
looks in one directory inside one of them, the root itself or a folder below
it, and one level below that, with the import detector
(``boardtape.builtin.storage_local.detect.scan_import_dir``): regular,
non-hidden files only, never through a symlink. ``resolve_directory`` finds
the root a directory is in, and refuses one outside every root (CLI-6).

**What a file is.** Its name carries the source identifier the way yt-dlp
writes it, ``Title [<id>].m4a``: the last bracketed group before the
extension. The identifier is a YouTube video id, eleven letters, digits,
``-`` or ``_``, and the file becomes the YouTube item with that id, so a
later download of the same video finds it in the library (PIPE-3). The rest
of the name is the performance's title, and the folder it is in, one level
below the scanned directory, its performer, as yt-dlp's
``%(uploader)s/%(title)s [%(id)s].%(ext)s`` lays them out.

**The report** (IMP-2) lists each file that would be imported, with the
performance it would become, and each that would be skipped, with why:

- ``unsupported_type``: not an ``.m4a`` file;
- ``no_identifier``: an ``.m4a`` whose name carries no identifier;
- ``ambiguous_identifier``: a name with more than one identifier in it, or an
  identifier that more than one file of the scan carries;
- ``in_library``: its source item is in the library already;
- ``queued``: its source item is in the library and still has a step queued
  or running.

**Queueing** (IMP-3) creates the performance and its recording (``origin``
``import``, ``import_path`` the file's path relative to its root) and queues
one ``pipeline.import`` job per accepted file. Each file's recording is made
in a transaction of its own that commits before its job is queued. Running
the same import again queues nothing (IMP-5): every file is in the library
by then. A recording an earlier run made but whose job it never queued (a
crash between the two) is imported again.

**The job** (``run_import_file``) opens the file only with
``open_import_file``, which walks from the root without following a link,
and copies it into the recording's working copy only with ``stage_copy_fd``
(ADR-0020, IMP-4). A file that is no longer the one the scan saw (another
device, inode, size or modification time) is refused, and so is a root that
is no longer configured. The original is only read: never modified, moved or
deleted. Then probe, plan, render and publish are queued behind it, as for a
download.
"""

from __future__ import annotations

import asyncio
import errno
import os
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from boardtape_sdk import JobContext, SourceKind, SourceRef, clean_text

from ..builtin.source_youtube import VIDEO_ID_RE, parse_youtube_url
from ..builtin.storage_local.detect import (
    AUDIO_SUFFIXES,
    ScannedFile,
    open_import_file,
    scan_import_dir,
)
from ..db.models import (
    Job,
    JobStatus,
    Performance,
    PerformanceState,
    PluginInstance,
    PluginKind,
    Recording,
)
from ..errors import BoardtapeError
from ..jobs.backend import JobBackend, JobRecord, JobSpec
from ..renditions.tags import normalize_artist
from ..storage.atomic import UnsafePathError, stage_copy_fd
from .core import (
    IMPORT_FILE,
    PLAN,
    PROBE,
    PUBLISH,
    RENDER,
    Services,
    dedupe_key,
    enqueue_chain,
    load,
    write_session,
)
from .errors import WorkingCopyMissing
from .files import recording_dir, relative
from .media import THUMBNAIL_NAME, working_copy

__all__ = [
    "IMPORT_FILE",
    "ORIGIN_IMPORT",
    "Accepted",
    "ImportFileChanged",
    "ImportFileMissing",
    "ImportResult",
    "ImportRootInvalid",
    "QueueFailure",
    "Queued",
    "Report",
    "SkipReason",
    "Skipped",
    "configured_root",
    "identifier_of",
    "queue_import",
    "resolve_directory",
    "run_import_file",
    "scan",
]

#: How an imported recording came into the library (``recordings.origin``).
ORIGIN_IMPORT: Final = "import"
#: The source an import's identifiers belong to (``YouTubeSource.id``).
IMPORT_SOURCE: Final = "youtube"
#: The steps queued behind the import, as ingest queues those behind the download.
AFTER_IMPORT: Final = (PROBE, PLAN, RENDER, PUBLISH)

#: A bracketed group in a file name: ``[...]`` with no bracket inside.
_GROUP = re.compile(r"\[([^\[\]]*)\]")


class SkipReason(StrEnum):
    """Why a scanned file is not imported (IMP-2)."""

    UNSUPPORTED_TYPE = "unsupported_type"
    NO_IDENTIFIER = "no_identifier"
    AMBIGUOUS_IDENTIFIER = "ambiguous_identifier"
    IN_LIBRARY = "in_library"
    QUEUED = "queued"


class ImportRootInvalid(BoardtapeError):
    """No import root is set up, the directory is outside every one, or it cannot be read."""

    code = "import.root_invalid"


class ImportFileChanged(BoardtapeError):
    """The file is not the one the scan found: replaced, or swapped for a link (IMP-4)."""

    code = "import.file_changed"


class ImportFileMissing(BoardtapeError):
    """The file the scan found is no longer there."""

    code = "import.file_missing"


@dataclass(frozen=True)
class Accepted:
    """A file that would be imported, and the performance it would become."""

    path: str
    source: str
    source_id: str
    title: str | None
    performer: str | None


@dataclass(frozen=True)
class Skipped:
    """A file that would be skipped, why, and the performance it already is, if any."""

    path: str
    reason: SkipReason
    message: str
    performance_id: int | None = None


@dataclass(frozen=True)
class Report:
    """What an import of ``directory`` (relative to ``root``) would do (IMP-2)."""

    root: Path
    directory: PurePosixPath
    accepted: tuple[Accepted, ...]
    skipped: tuple[Skipped, ...]
    #: What the scan saw of each accepted file, for its job (IMP-4).
    files: dict[str, ScannedFile] = field(default_factory=dict, repr=False, compare=False)


@dataclass(frozen=True)
class Queued:
    """A file whose import job was queued."""

    path: str
    performance_id: int
    job_id: int


@dataclass(frozen=True)
class QueueFailure:
    """A file whose import could not be queued, and why."""

    path: str
    message: str


@dataclass(frozen=True)
class ImportResult:
    """What a real run did: the report as it stood once queueing ended, and the jobs."""

    report: Report
    queued: tuple[Queued, ...]
    failed: tuple[QueueFailure, ...]


# ------------------------------------------------------------------ the root


def _within(path: Path, root: Path) -> PurePosixPath | None:
    try:
        return PurePosixPath(*path.relative_to(root).parts)
    except ValueError:
        return None


def resolve_directory(roots: Sequence[Path], directory: Path) -> tuple[Path, PurePosixPath]:
    """The import root ``directory`` is in, and ``directory`` relative to it (CLI-6).

    ``directory`` is a path as this process sees it: absolute, or relative to
    the working directory. It is compared with each root as written first,
    then with both resolved, so a root that is a symlink can be named either
    way; the innermost root that holds it wins. Anything outside every root,
    and any root that is not configured, is refused with ``ImportRootInvalid``.
    Nothing is opened here: the scan walks from the root without following a
    link (``scan_import_dir``).
    """
    if not roots:
        raise ImportRootInvalid(
            "No import root is set up, so nothing can be imported.",
            hint="Set imports.roots (BOARDTAPE__IMPORTS__ROOTS) to the folders Boardtape may "
            "import from, then restart Boardtape.",
        )
    wanted = Path(os.path.normpath(Path.cwd() / directory))
    found: list[tuple[Path, PurePosixPath]] = []
    for root in roots:
        inside = _within(wanted, root)
        if inside is None:
            try:
                inside = _within(Path(os.path.realpath(wanted)), Path(os.path.realpath(root)))
            except OSError:
                inside = None
        if inside is not None:
            found.append((root, inside))
    if not found:
        shown = ", ".join(str(root) for root in roots)
        raise ImportRootInvalid(
            f"{wanted} is not inside an import root.",
            hint=f"Import from one of: {shown}.",
        )
    return max(found, key=lambda pair: len(pair[0].parts))


def configured_root(roots: Sequence[Path], root: str | Path) -> Path:
    """``root`` if it is one of ``roots``, as written; ``ImportRootInvalid`` if not."""
    wanted = Path(os.path.normpath(root)) if str(root) else None
    for candidate in roots:
        if wanted == candidate:
            return candidate
    raise ImportRootInvalid(
        f"{root} is not an import root.",
        hint="Choose one of the import roots that Boardtape lists.",
    )


def _relative_directory(directory: str | PurePosixPath) -> PurePosixPath:
    path = PurePosixPath(str(directory) or ".")
    if path.is_absolute() or ".." in path.parts:
        raise ImportRootInvalid(
            f"{directory} is not a folder inside the import root.",
            hint="Give the folder relative to the root, without '..'.",
        )
    return path


# ------------------------------------------------------------------ the name


def identifier_of(name: str) -> tuple[str | None, SkipReason | None]:
    """The source identifier in a file's name, or why there is none to use.

    The identifier is the last bracketed group, which must end the name before
    its extension. A name with another group that is an identifier too is
    ambiguous: which of the two the file is cannot be told.
    """
    suffix = next((s for s in AUDIO_SUFFIXES if name.endswith(s)), None)
    if suffix is None:
        return None, SkipReason.UNSUPPORTED_TYPE
    stem = name[: -len(suffix)]
    groups = _GROUP.findall(stem)
    if not stem.endswith("]") or not groups or not VIDEO_ID_RE.fullmatch(groups[-1]):
        return None, SkipReason.NO_IDENTIFIER
    ids = {group for group in groups if VIDEO_ID_RE.fullmatch(group)}
    if len(ids) > 1:
        return None, SkipReason.AMBIGUOUS_IDENTIFIER
    return groups[-1], None


def _title_of(name: str, source_id: str) -> str | None:
    stem = name[: -len(".m4a")]
    stem = stem[: stem.rfind(f"[{source_id}]")]
    return clean_text(stem.strip()) or None


def _performer_of(path: PurePosixPath, directory: PurePosixPath) -> str | None:
    inside = path.relative_to(directory) if directory.parts else path
    if len(inside.parts) < 2:
        return None
    return normalize_artist(inside.parts[0]) or None


def _ref(source_id: str) -> SourceRef:
    ref = parse_youtube_url(f"https://www.youtube.com/watch?v={source_id}")
    assert ref is not None and ref.kind == SourceKind.ITEM  # VIDEO_ID_RE matched
    return ref


_MESSAGES: Final = {
    SkipReason.UNSUPPORTED_TYPE: "Not an .m4a file.",
    SkipReason.NO_IDENTIFIER: "Its name carries no source identifier, such as 'Title [id].m4a'.",
    SkipReason.AMBIGUOUS_IDENTIFIER: "Its name carries more than one source identifier.",
    SkipReason.IN_LIBRARY: "It is in the library already.",
    SkipReason.QUEUED: "It is in the library already, and its jobs are still queued or running.",
}

_ACTIVE: Final = (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.CANCELLING)


# ------------------------------------------------------------------ the scan


def _scan_files(root: Path, directory: PurePosixPath) -> list[ScannedFile]:
    shown = root / directory if directory.parts else root
    try:
        return scan_import_dir(root, directory if directory.parts else ".")
    except UnsafePathError:
        raise ImportRootInvalid(
            f"{shown} is reached through a symbolic link, which an import never follows.",
            hint="Import from the folder the link points to, inside an import root.",
        ) from None
    except FileNotFoundError:
        raise ImportRootInvalid(
            f"{shown} does not exist.",
            hint="In a container, check that the import root is mounted.",
        ) from None
    except NotADirectoryError:
        raise ImportRootInvalid(f"{shown} is not a folder.") from None
    except PermissionError:
        raise ImportRootInvalid(
            f"{shown} cannot be read by this process.",
            hint="Give the user Boardtape runs as read access to it.",
        ) from None
    except OSError as exc:
        raise ImportRootInvalid(f"{shown} cannot be read: {exc.strerror or exc}") from None


@dataclass(frozen=True)
class _InLibrary:
    performance_id: int
    origin: str
    jobs: int
    active: bool


async def _in_library(
    db: AsyncSession, library_id: int, ids: Sequence[str]
) -> dict[str, _InLibrary]:
    """The source items among ``ids`` already in the library, by id."""
    found: dict[str, _InLibrary] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        rows = await db.execute(
            select(Recording.external_id, Recording.performance_id, Recording.origin).where(
                Recording.library_id == library_id,
                Recording.source == IMPORT_SOURCE,
                Recording.source_kind == SourceKind.ITEM,
                Recording.external_id.in_(chunk),
            )
        )
        for external_id, performance_id, origin in rows:
            statuses = list(
                (
                    await db.scalars(select(Job.status).where(Job.performance_id == performance_id))
                ).all()
            )
            found[external_id] = _InLibrary(
                performance_id, origin, len(statuses), any(s in _ACTIVE for s in statuses)
            )
    return found


async def scan(
    engine: AsyncEngine, library_id: int, root: Path, directory: str | PurePosixPath = "."
) -> Report:
    """The dry run: what importing ``directory`` of ``root`` into the library would do (IMP-2).

    ``root`` must be a configured import root and the library must exist: the
    caller checks both. Reads the import root and the database, and changes
    nothing.
    """
    folder = _relative_directory(directory)
    files = await asyncio.to_thread(_scan_files, root, folder)
    named: list[tuple[ScannedFile, str]] = []
    skipped: list[Skipped] = []
    for file in files:
        source_id, reason = identifier_of(file.path.name)
        if source_id is None:
            assert reason is not None
            skipped.append(Skipped(str(file.path), reason, _MESSAGES[reason]))
        else:
            named.append((file, source_id))
    counts = Counter(source_id for _, source_id in named)
    async with AsyncSession(engine) as db:
        present = await _in_library(db, library_id, sorted(counts))
    accepted: list[Accepted] = []
    kept: dict[str, ScannedFile] = {}
    for file, source_id in named:
        path = str(file.path)
        if counts[source_id] > 1:
            skipped.append(
                Skipped(
                    path,
                    SkipReason.AMBIGUOUS_IDENTIFIER,
                    f"{counts[source_id]} files carry the identifier {source_id}.",
                )
            )
            continue
        there = present.get(source_id)
        if there is not None and not (there.origin == ORIGIN_IMPORT and there.jobs == 0):
            reason = SkipReason.QUEUED if there.active else SkipReason.IN_LIBRARY
            skipped.append(Skipped(path, reason, _MESSAGES[reason], there.performance_id))
            continue
        accepted.append(
            Accepted(
                path=path,
                source=IMPORT_SOURCE,
                source_id=source_id,
                title=_title_of(file.path.name, source_id),
                performer=_performer_of(file.path, folder),
            )
        )
        kept[path] = file
    return Report(
        root=root,
        directory=folder,
        accepted=tuple(sorted(accepted, key=lambda a: a.path)),
        skipped=tuple(sorted(skipped, key=lambda s: s.path)),
        files=kept,
    )


# ------------------------------------------------------------------ queueing


async def _source_instance(engine: AsyncEngine) -> int | None:
    """The first enabled YouTube source instance, which a later download would use."""
    async with AsyncSession(engine) as db:
        return await db.scalar(
            select(PluginInstance.id)
            .where(
                PluginInstance.kind == PluginKind.SOURCE,
                PluginInstance.plugin == IMPORT_SOURCE,
                PluginInstance.enabled.is_(True),
            )
            .order_by(PluginInstance.id)
            .limit(1)
        )


async def _find_or_create(
    engine: AsyncEngine,
    library_id: int,
    accepted: Accepted,
    source_instance_id: int | None,
    created_by: int | None,
) -> tuple[int, bool]:
    """The file's performance id, and whether it still needs its job; created if new."""
    ref = _ref(accepted.source_id)
    async with write_session(engine) as db:
        recording = await db.scalar(
            select(Recording).where(
                Recording.library_id == library_id,
                Recording.source == ref.source,
                Recording.source_kind == ref.kind,
                Recording.external_id == ref.id,
            )
        )
        if recording is not None:
            jobs = await db.scalar(
                select(Job.id).where(Job.performance_id == recording.performance_id).limit(1)
            )
            needs_job = recording.origin == ORIGIN_IMPORT and jobs is None
            if needs_job:
                recording.import_path = accepted.path
            return recording.performance_id, needs_job
        performance = Performance(
            library_id=library_id,
            state=PerformanceState.QUEUED,
            title=accepted.title,
            performer=accepted.performer,
            created_by=created_by,
        )
        db.add(performance)
        await db.flush()
        db.add(
            Recording(
                library_id=library_id,
                performance_id=performance.id,
                origin=ORIGIN_IMPORT,
                source_instance_id=source_instance_id,
                source=ref.source,
                source_kind=ref.kind,
                external_id=ref.id,
                source_url=ref.url,
                import_path=accepted.path,
                created_by=created_by,
            )
        )
        await db.flush()
        return performance.id, True


def _payload(root: Path, file: ScannedFile) -> dict[str, Any]:
    return {
        "root": str(root),
        "path": str(file.path),
        "device": file.device,
        "inode": file.inode,
        "size": file.size,
        "mtime_ns": file.mtime_ns,
    }


async def queue_import(
    engine: AsyncEngine,
    backend: JobBackend,
    library_id: int,
    root: Path,
    directory: str | PurePosixPath = ".",
    *,
    created_by: int | None = None,
) -> ImportResult:
    """The real run: scan, then queue one import job per accepted file (IMP-3, IMP-5).

    A file whose import cannot be queued is reported in ``failed``, and the
    others are still queued. A file another run queued meanwhile is moved to
    the report's skipped files, as ``queued``.
    """
    report = await scan(engine, library_id, root, directory)
    source_instance_id = await _source_instance(engine) if report.accepted else None
    accepted: list[Accepted] = []
    skipped = list(report.skipped)
    queued: list[Queued] = []
    failed: list[QueueFailure] = []
    for item in report.accepted:
        try:
            try:
                performance_id, needs_job = await _find_or_create(
                    engine, library_id, item, source_instance_id, created_by
                )
            except IntegrityError:  # PostgreSQL: another run added it at the same moment
                performance_id, needs_job = await _find_or_create(
                    engine, library_id, item, source_instance_id, created_by
                )
            if not needs_job:
                skipped.append(
                    Skipped(
                        item.path, SkipReason.QUEUED, _MESSAGES[SkipReason.QUEUED], performance_id
                    )
                )
                continue
            enqueued = await backend.enqueue(
                JobSpec(
                    kind=IMPORT_FILE,
                    payload=_payload(root, report.files[item.path]),
                    library_id=library_id,
                    performance_id=performance_id,
                    dedupe_key=dedupe_key(IMPORT_FILE, performance_id),
                    created_by=created_by,
                )
            )
        except Exception as exc:
            message = exc.message if isinstance(exc, BoardtapeError) else type(exc).__name__
            failed.append(QueueFailure(item.path, f"It could not be queued: {message}"))
            continue
        accepted.append(item)
        queued.append(Queued(item.path, performance_id, enqueued.job.id))
    final = Report(
        root=report.root,
        directory=report.directory,
        accepted=tuple(accepted),
        skipped=tuple(sorted(skipped, key=lambda s: s.path)),
        files=report.files,
    )
    return ImportResult(final, tuple(queued), tuple(failed))


# ------------------------------------------------------------------ the job


def _changed(path: str) -> ImportFileChanged:
    return ImportFileChanged(
        f"{path} changed after it was scanned, so it was not imported.",
        hint="Import the folder again: the new scan sees the file as it is now.",
    )


def _copy(
    work_dir: Path, recording_id: int, root: Path, payload: dict[str, Any]
) -> tuple[str, str]:
    """Copy the scanned file into the recording's folder; its relative path and hash.

    Opened only through ``open_import_file`` and copied only with
    ``stage_copy_fd`` (ADR-0020): the scanned path is never resolved again.
    """
    path = str(payload["path"])
    seen = (payload["device"], payload["inode"], payload["size"], payload["mtime_ns"])
    try:
        fd = open_import_file(root, path)
    except UnsafePathError:
        raise _changed(path) from None
    except FileNotFoundError:
        raise ImportFileMissing(
            f"{path} is no longer in the import root.",
            hint="Put the file back and retry this job, or import the folder again.",
        ) from None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise _changed(path) from None
        raise
    try:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns) != seen:
            raise _changed(path)
        folder = recording_dir(work_dir, recording_id)
        final = folder / "audio.m4a"
        for stale in folder.glob("audio.*"):
            if stale.name != final.name:
                stale.unlink(missing_ok=True)
        (folder / THUMBNAIL_NAME).unlink(missing_ok=True)
        digest = stage_copy_fd(fd, final, root=work_dir)
        after = os.fstat(fd)
        if (after.st_size, after.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
            final.unlink(missing_ok=True)
            raise _changed(path)
    finally:
        os.close(fd)
    return relative(work_dir, final), "sha256:" + digest


async def run_import_file(services: Services, job: JobRecord, ctx: JobContext) -> dict[str, Any]:
    """The import job: the file into the working copy, then the rest of the chain (IMP-3)."""
    async with AsyncSession(services.engine, expire_on_commit=False) as db:
        recording = (await load(db, job.performance_id)).recording
    try:
        await working_copy(services.work_dir, recording, verify=True)
        copied, digest = False, recording.working_copy_hash
    except WorkingCopyMissing:
        payload = dict(job.payload or {})
        root = configured_root(services.import_roots, str(payload.get("root", "")))
        ctx.progress(0.0, stage="import", message="Copying the file from the import root.")
        stored, digest = await asyncio.to_thread(
            _copy, services.work_dir, recording.id, root, payload
        )
        async with write_session(services.engine) as db:
            loaded = await load(db, job.performance_id)
            loaded.recording.working_copy = stored
            loaded.recording.working_copy_hash = digest
            performance_id, library_id = loaded.performance.id, loaded.library.id
        copied = True
    else:
        assert job.performance_id is not None and job.library_id is not None
        performance_id, library_id = job.performance_id, job.library_id
    jobs = await enqueue_chain(
        services.backend,
        performance_id=performance_id,
        library_id=library_id,
        kinds=AFTER_IMPORT,
        after=job.id,
        created_by=job.created_by,
    )
    ctx.progress(1.0, stage="import", message="Copied the file.")
    return {"copied": copied, "content_hash": digest, "jobs": jobs}
