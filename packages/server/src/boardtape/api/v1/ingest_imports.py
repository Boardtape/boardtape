# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The local import routes: scan an import root and queue what it holds (ING-15, work package 6.7).

The Ingest screen does what ``boardtape import-dir`` does (CLI-6), with the
same report (IMP-2):

- ``GET /api/v1/ingest/import-roots``: the import roots that ``imports.roots``
  names, as the server sees them. Empty when local import is off.
- ``POST /api/v1/libraries/{library_id}/ingest/imports/scan``: the dry run of
  importing a folder of one root into the library. It reads the folder and
  the library, and changes nothing.
- ``POST /api/v1/libraries/{library_id}/ingest/imports``: the real run: scan
  again and queue one ``pipeline.import`` job per accepted file (IMP-3). The
  answer is the report as it stood once queueing ended, with each queued
  job. Sending it again queues nothing: every file is in the library by then
  (IMP-5, API-5).

The root is named as the roots route lists it, and the folder relative to it:
nothing outside a configured root can be named (SEC-8), and the folder is
opened from the root without following a link
(``boardtape.pipeline.import_dir``).

**Transactions.** Each route ends its own transaction before the scan, which
reads on a connection of its own, and before queueing, which writes on
connections of their own (``api.deps``).

**Authorization.** Listing the roots is instance-wide. Scanning into a
library is previewing what would be added to it, and queueing is adding to
it (ADR-0003): ``INGEST_PREVIEW`` and ``INGEST_ADD``.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

import pathlib
from typing import Annotated

from fastapi import APIRouter, Path
from pydantic import BaseModel, Field, StringConstraints

from ...auth.authorize import INGEST_ADD, INGEST_PREVIEW, INGEST_RECOGNISE, Actor
from ...db.models import Library
from ...pipeline.import_dir import ImportRootInvalid, Report, configured_root
from ...pipeline.runner import Pipeline
from ..deps import DbSession, library_in_path, require
from ..errors import FieldError, NotFound, ValidationFailed
from ..job_deps import JobBackendDep
from .events import JobSummary
from .ingest import PipelineDep

__all__ = [
    "ImportAccepted",
    "ImportFolder",
    "ImportQueued",
    "ImportReport",
    "ImportRoot",
    "ImportRoots",
    "ImportSkipped",
    "QueuedImport",
    "router",
]

router = APIRouter(tags=["ingest"])

LibraryId = Annotated[int, Path(description="The library's id.")]

#: The longest root or folder accepted, in characters.
MAX_PATH_LENGTH = 4096


class ImportRoot(BaseModel):
    """An import root: a folder on the server that files may be imported from (IMP-1)."""

    path: str = Field(description="The folder, as the server sees it.")


class ImportRoots(BaseModel):
    """The import roots that ``imports.roots`` names."""

    roots: list[ImportRoot]
    hint: str | None = Field(description="How to set one up; null when there is one.")


class ImportFolder(BaseModel):
    """A folder to import from: an import root, or a folder inside one."""

    root: Annotated[
        str,
        StringConstraints(min_length=1, max_length=MAX_PATH_LENGTH),
        Field(description="The import root, as ``GET /api/v1/ingest/import-roots`` lists it."),
    ]
    directory: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=MAX_PATH_LENGTH),
        Field(description='A folder inside the root, relative to it; "." for the root itself.'),
    ] = "."


class ImportAccepted(BaseModel):
    """A file that would be imported, and the performance it would become (IMP-2)."""

    path: str = Field(description="The file, relative to the root.")
    source: str = Field(description="The source its identifier belongs to.")
    source_id: str = Field(description="The identifier its name carries.")
    title: str | None = Field(description="The performance's title, from the file's name.")
    performer: str | None = Field(description="Its performer, from the folder it is in.")


class ImportSkipped(BaseModel):
    """A file that would be skipped, and why (IMP-2)."""

    path: str = Field(description="The file, relative to the root.")
    reason: str = Field(
        description="unsupported_type, no_identifier, ambiguous_identifier, in_library or "
        "queued. More values may be added within v1."
    )
    message: str = Field(description="The reason, in words.")
    performance_id: int | None = Field(
        description="The performance it already is in the library; null when it is not."
    )


class ImportReport(BaseModel):
    """What importing a folder does with each file in it (IMP-2)."""

    library_id: int
    root: str
    directory: str
    accepted: list[ImportAccepted] = Field(description="The files imported, or to import.")
    skipped: list[ImportSkipped] = Field(description="The files skipped, with the reason.")


class QueuedImport(BaseModel):
    """A file whose import job was queued."""

    path: str
    performance_id: int
    job: JobSummary


class ImportFailure(BaseModel):
    """A file whose import job could not be queued."""

    path: str
    message: str


class ImportQueued(BaseModel):
    """What a real run did: the report, the jobs it queued, and any it could not (IMP-3)."""

    report: ImportReport
    queued: list[QueuedImport]
    failed: list[ImportFailure]


def _report_out(library_id: int, report: Report) -> ImportReport:
    return ImportReport(
        library_id=library_id,
        root=str(report.root),
        directory=str(report.directory),
        accepted=[
            ImportAccepted(
                path=a.path,
                source=a.source,
                source_id=a.source_id,
                title=a.title,
                performer=a.performer,
            )
            for a in report.accepted
        ],
        skipped=[
            ImportSkipped(
                path=s.path, reason=s.reason, message=s.message, performance_id=s.performance_id
            )
            for s in report.skipped
        ],
    )


def _refused(error: ImportRootInvalid, field: str) -> ValidationFailed:
    return ValidationFailed(
        error.message,
        code=error.code,
        hint=error.hint,
        fields=[FieldError(location="body", field=field, message=error.message, code=error.code)],
    )


async def _checked(
    db: DbSession, pipeline: Pipeline, library_id: int, body: ImportFolder
) -> pathlib.Path:
    """The configured root the body names; the library must exist. Ends the transaction."""
    library = await db.get(Library, library_id)
    await db.commit()  # the scan reads, and the queueing writes, on connections of their own
    if library is None:
        raise NotFound(f"There is no library {library_id}.")
    try:
        return configured_root(pipeline.services.import_roots, body.root)
    except ImportRootInvalid as exc:
        raise _refused(exc, "root") from None


@router.get(
    "/ingest/import-roots",
    operation_id="ingest_import_roots",
    dependencies=[require(INGEST_RECOGNISE)],
)
async def import_roots(pipeline: PipelineDep) -> ImportRoots:
    """The import roots files can be imported from (IMP-1, ING-15)."""
    roots = [ImportRoot(path=str(root)) for root in pipeline.services.import_roots]
    hint = (
        None
        if roots
        else "Local import is off. Set imports.roots (BOARDTAPE__IMPORTS__ROOTS) to the folders "
        "Boardtape may import from, then restart it."
    )
    return ImportRoots(roots=roots, hint=hint)


@router.post(
    "/libraries/{library_id}/ingest/imports/scan",
    operation_id="ingest_imports_scan",
    dependencies=[require(INGEST_PREVIEW, library_in_path)],
)
async def scan_import(
    library_id: LibraryId,
    body: ImportFolder,
    db: DbSession,
    pipeline: PipelineDep,
) -> ImportReport:
    """What importing the folder would do with each file: the dry run (IMP-2, ING-15)."""
    root = await _checked(db, pipeline, library_id, body)
    try:
        report = await pipeline.scan_files(library_id, root, body.directory)
    except ImportRootInvalid as exc:
        raise _refused(exc, "directory") from None
    return _report_out(library_id, report)


@router.post(
    "/libraries/{library_id}/ingest/imports",
    operation_id="ingest_imports_queue",
)
async def queue_import(
    library_id: LibraryId,
    body: ImportFolder,
    actor: Annotated[Actor, require(INGEST_ADD, library_in_path)],
    db: DbSession,
    pipeline: PipelineDep,
    backend: JobBackendDep,
) -> ImportQueued:
    """Queue one import job per file the scan accepts (IMP-3). Idempotent (IMP-5, API-5)."""
    root = await _checked(db, pipeline, library_id, body)
    try:
        result = await pipeline.import_files(
            library_id, root, body.directory, created_by=actor.user_id
        )
    except ImportRootInvalid as exc:
        raise _refused(exc, "directory") from None
    queued: list[QueuedImport] = []
    for item in result.queued:
        record = await backend.get(item.job_id)
        if record is not None:
            queued.append(
                QueuedImport(
                    path=item.path, performance_id=item.performance_id, job=JobSummary.of(record)
                )
            )
    return ImportQueued(
        report=_report_out(library_id, result.report),
        queued=queued,
        failed=[ImportFailure(path=f.path, message=f.message) for f in result.failed],
    )
