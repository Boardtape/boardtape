# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The tracklist half of Ingest: a draft's preview, and its submission (work package 5.6).

A *draft* is a tracklist the operator handed in, as the Ingest screen holds it
before it is confirmed: a document (a bookmarklet export, dropped, pasted or
handed over in the address), and, when the tracklist names no recording or
one that is not in the library, the performance the operator picked or the
address they entered for its recording (ING-9).

- ``POST /api/v1/libraries/{library_id}/ingest/tracklists/preview``: read the
  draft and answer with what it holds and the chapter plan it gives (ING-8):
  the provider, the set's title and performer, the recording it names, every
  row with its timecode, artist and title, whether it starts a chapter, is
  merged into one (``w/``, or the same timecode) or is skipped and why, and
  any warning; and the performance it is for. It stores nothing and queues
  nothing (ING-11). The chapter editor's plan preview (work package 5.7)
  calls it too, so the answer's shape is kept stable within v1.
- ``POST /api/v1/libraries/{library_id}/ingest/tracklists``: check the draft
  again, with the same rules as the preview, and queue the import job
  (``tracklist.import``, ``boardtape.pipeline.tracklists``), which stores the
  tracklist and requests a republish (ING-11). The answer is ``202`` with the
  job and the performance. Sending the same draft again returns the same job
  and queues nothing (ING-12, API-5): while that job is queued or running,
  and once it has succeeded. A draft whose import failed or was cancelled is
  queued again.

**Fewer chapters** (SET-2, revision 21). When the draft's tracklist would
become the performance's active one by SET-2's order but gives it fewer
chapters than the active one does, the preview says so in ``fewer_chapters``,
with both counts. Both are chapter plans (ING-8) against the same recording
length: the one the preview shows, and the active tracklist's. There is no
question when the performance has no active tracklist, or when the operator
has chosen or edited one (PD-6), since the import does not replace it then.
The operator's answer comes with the submission, in the draft's own
``fewer_chapters``, which names the active tracklist it is about. The server
asks again: with no answer, a submission the question applies to is refused
with ``409`` ``tracklist.fewer_chapters``; an answer about a tracklist that is
no longer the active one is refused with ``409`` ``tracklist.active_changed``.
Either way the Ingest screen previews the draft again and asks anew. An
answer about the tracklist still active is applied as given, since it is the
operator's choice (``boardtape.pipeline.tracklists``, "Fewer chapters").

**Refusals** (ING-10). A draft that cannot be read is refused with ``422``
and a code that says which limit or rule it broke, in the operator's terms:
``tracklist.too_large``, ``tracklist.too_many_rows``,
``tracklist.field_too_long``, ``tracklist.not_an_export``,
``tracklist.damaged``, or ``tracklist.invalid`` for any other rule, with the
detail in the message. ``tracklist.no_importer`` says no setlist provider set
up can read it, and, on submission only, ``tracklist.no_performance`` says
the operator must pick a performance or enter an address first (ING-9). The
message never says that the address and the downloaded file are the same.

**Size** (SEC-4). A document is at most ``MAX_DOCUMENT_BYTES``, 2 MiB, and
larger is ``tracklist.too_large``. Both routes accept a body of up to
``BODY_LIMIT_BYTES``, 3 MiB, through ``BodyLimit``'s ``larger``
(``api.app``), enough for a 2 MiB document in base64 in JSON; a larger body
is ``413`` before it is read. Every other route keeps the global 1 MiB.

**Transactions.** Neither route holds a transaction while the importer
runs: each commits first (rule 12 of the implementation plan). ``claims``,
which reads the address the operator entered, is synchronous and offline.

**Authorization.** Both are actions on the library: the preview is
``ingest.preview``, the submission ``ingest.add``.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

import asyncio
import base64
import binascii
import datetime as dt
import json
import logging
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final, Literal

from fastapi import APIRouter
from fastapi import Path as PathParam
from pydantic import BaseModel, Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import (
    MAX_START_MS,
    EntryTime,
    ImportPayload,
    PluginError,
    SetlistCandidate,
    SetlistImporter,
    load_stored,
)

from ...auth.authorize import INGEST_ADD, INGEST_PREVIEW, Actor
from ...builtin.setlist_1001tl import parser as export
from ...chapters.planner import CueTrack, Group, PlanError, Skipped, group_entries, plan_chapters
from ...chapters.timecode import FRAMES_PER_SECOND, format_hms, to_frames
from ...db.models import (
    Job,
    JobStatus,
    Library,
    Performance,
    PerformanceState,
    Recording,
    Tracklist,
)
from ...jobs.redact import RedactingFilter, redact
from ...pipeline.core import Services
from ...pipeline.errors import TracklistImporterMissing
from ...pipeline.tracklists import (
    IMPORT,
    ImportRequest,
    Target,
    find_importer,
    import_spec,
    replaced_active,
    resolve_target,
    timed_rows,
)
from ...plugins.instances import PLUGIN_LOGGER, CallContext
from ..deps import DbSession, library_in_path, require
from ..errors import ApiError, Conflict, FieldError, NotFound, ValidationFailed
from ..job_deps import JobBackendDep
from .events import JobSummary
from .ingest import MAX_URL_LENGTH, PerformanceRef, PipelineDep
from .jobs import record_of
from .performances import PlannedChapter

__all__ = [
    "BODY_LIMIT_BYTES",
    "MAX_DOCUMENT_BYTES",
    "PATH",
    "DraftPlan",
    "DraftRow",
    "DraftTracklist",
    "FewerChapters",
    "FewerChaptersAnswer",
    "NamedRecording",
    "TracklistDraft",
    "TracklistPreview",
    "TracklistSubmitted",
    "TracklistTarget",
    "draft_tracklist",
    "router",
]

log = logging.getLogger(__name__)

router = APIRouter(tags=["ingest"])

#: The routes' path below ``root_path``, as ``BodyLimit``'s ``larger`` names it.
PATH: Final = "/api/v1/libraries/{library_id}/ingest/tracklists"
#: The largest document a draft may hold (SEC-4): the bookmarklet's own limit.
MAX_DOCUMENT_BYTES: Final = export.MAX_BYTES
#: The largest body either route accepts (SEC-4): a 2 MiB document in base64 in JSON.
BODY_LIMIT_BYTES: Final = 3 * 1024 * 1024
#: How long the importer may take to read a draft, in seconds.
IMPORT_TIMEOUT: Final = 30.0
#: The longest plugin id or file name accepted, in characters.
MAX_NAME_LENGTH: Final = 255
#: Planning a recording whose length is not known yet: past any timecode a row may hold.
_OPEN_END_SECONDS: Final = MAX_START_MS / 1000 + 1

LibraryId = Annotated[int, PathParam(description="The library's id.")]


# ------------------------------------------------------------------ the models


class FewerChaptersAnswer(BaseModel):
    """The operator's answer when a draft gives fewer chapters than the active tracklist."""

    choice: Literal["keep_active", "use_import"] = Field(
        description="keep_active: the active tracklist stays, and the import is stored "
        "beside it; use_import: the import becomes active."
    )
    active_tracklist_id: int = Field(
        description="The active tracklist the question was about, as the preview named it."
    )


class TracklistDraft(BaseModel):
    """A tracklist handed in on the Ingest screen, and the performance it is for (ING-9).

    The document is ``content``, its bytes in base64, or ``data``, a JSON
    value, or both; at most 2 MiB in all.
    """

    content: str | None = Field(
        default=None,
        description="The document's bytes, in base64: a file as dropped, or text as pasted, "
        "in UTF-8.",
        json_schema_extra={"contentEncoding": "base64"},
    )
    data: Any = Field(default=None, description="The document as a JSON value.")
    filename: Annotated[str, StringConstraints(max_length=MAX_NAME_LENGTH)] | None = Field(
        default=None, description="The dropped file's name, if it was a file."
    )
    media_type: Annotated[str, StringConstraints(max_length=MAX_NAME_LENGTH)] | None = Field(
        default=None, description="The dropped file's type, if the browser gave one."
    )
    importer: Annotated[str, StringConstraints(max_length=MAX_NAME_LENGTH)] | None = Field(
        default=None,
        description="The setlist plugin to read it with; null for any that reads it.",
    )
    instance_id: int | None = Field(
        default=None, description="The setlist instance to read it with, if one was chosen."
    )
    performance_id: int | None = Field(
        default=None, description="The performance the operator picked for it (ING-9)."
    )
    url: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_URL_LENGTH)
        ]
        | None
    ) = Field(
        default=None,
        description="The address the operator entered for its recording (ING-9).",
    )
    fewer_chapters: FewerChaptersAnswer | None = Field(
        default=None,
        description="The operator's answer to the preview's fewer_chapters question (SET-2). "
        "Null when there was none.",
    )

    @model_validator(mode="after")
    def _has_a_document(self) -> "TracklistDraft":
        if self.content is None and self.data is None:
            raise ValueError("give the document as content or as data")
        return self


class NamedRecording(BaseModel):
    """A recording, as a tracklist or an address names it."""

    source: str = Field(description="The source plugin, such as youtube.")
    kind: str = Field(description="item, playlist, channel or feed. More values may be added.")
    id: str = Field(description="Its id at the source.")
    url: str | None


class TracklistTarget(BaseModel):
    """The performance a draft is for (ING-9, PD-5).

    One of three: ``performance`` is in the library; or ``adds_recording`` is
    the recording the import adds to the library, and the tracklist waits for
    it; or neither, and ``reason`` says why, and the operator picks a
    performance or enters its recording's address before submitting.
    """

    performance: PerformanceRef | None
    adds_recording: NamedRecording | None
    reason: str | None = Field(description="Why there is no performance; null when there is.")


class DraftRow(BaseModel):
    """One row of a draft's tracklist, and what the chapter plan does with it (ING-8)."""

    position: int
    number: str | None = Field(description="The row's number as the tracklist gives it.")
    kind: str = Field(description="track, id, mashup, speech or interlude. More may be added.")
    artist: str | None
    title: str | None
    version: str | None
    label: str | None
    timecode: str | None = Field(description="The timecode as the tracklist gives it.")
    start_ms: int | None = Field(description="Where the timecode puts it; null if it has none.")
    status: str = Field(
        description="chapter: it starts a chapter; merged: it is part of another row's "
        "chapter; skipped: it is in no chapter, and skip_reason says why. More values may "
        "be added within v1."
    )
    chapter: int | None = Field(description="The chapter it starts or is part of.")
    merged_into: int | None = Field(description="The position of the row whose chapter it is in.")
    merged_because: str | None = Field(
        description="with: it is a w/ row; same_time: it has the same timecode. More may be added."
    )
    skip_reason: str | None
    warnings: list[str]


class DraftPlan(BaseModel):
    """The chapters a draft's tracklist gives the recording."""

    available: bool
    reason: str | None = Field(description="Why it gives no chapters; null when it does.")
    duration_ms: int | None = Field(
        description="The recording's length the plan was checked against. Null when it is not "
        "known yet: rows past the recording's end are then not found until it is."
    )
    chapters: list[PlannedChapter]


class DraftTracklist(BaseModel):
    """One tracklist a draft holds (ING-8)."""

    provider: str
    provider_ref: str | None
    title: str | None = Field(description="The set's title.")
    performer: str | None
    source_url: str | None = Field(description="Where the tracklist was exported from.")
    extracted_at: dt.datetime | None = Field(description="When it was exported.")
    recording: NamedRecording | None = Field(description="The recording it names; null if none.")
    row_count: int
    timed_rows: int = Field(description="How many of its rows have a time.")
    timed: bool = Field(description="Whether any row has a timecode.")
    rows: list[DraftRow]
    plan: DraftPlan


class FewerChapters(BaseModel):
    """A draft that would replace the active tracklist but give fewer chapters (SET-2).

    The operator answers before confirming: keep the active tracklist, or use
    the import. Both counts are chapter plans against the same recording length.
    """

    import_chapters: int = Field(description="The chapters the draft's tracklist gives.")
    active_chapters: int = Field(description="The chapters the active tracklist gives.")
    active_tracklist_id: int = Field(description="The active tracklist.")
    active_origin: str = Field(
        description="Where the active tracklist came from: import, edit, source_chapters or "
        "source_description. More may be added."
    )
    active_provider: str = Field(description="The setlist provider that read it.")


class TracklistPreview(BaseModel):
    """What a draft holds, the chapters it gives, and the performance it is for (ING-8).

    Stores nothing and queues nothing (ING-11).
    """

    library_id: int
    importer: str = Field(description="The setlist plugin that read it.")
    target: TracklistTarget
    tracklists: list[DraftTracklist] = Field(
        description="In the importer's order. The first is the one the import makes active, "
        "unless the operator chose another; most documents hold one."
    )
    fewer_chapters: FewerChapters | None = Field(
        default=None,
        description="Set when the import would replace the active tracklist but give fewer "
        "chapters (SET-2): the operator answers in the draft's fewer_chapters before "
        "confirming. Null otherwise.",
    )


class TracklistSubmitted(BaseModel):
    """A submitted draft: its import job, and the performance it is for (ING-12)."""

    library_id: int
    job: JobSummary = Field(description="The import job: its status, progress and error.")
    queued: bool = Field(
        description="False when the same draft's import was already queued, running or done."
    )
    target: TracklistTarget


# ------------------------------------------------------------------ refusals

_REFUSALS: Final[dict[str, tuple[str, str]]] = {
    export.TOO_LARGE: (
        "The tracklist is too large.",
        "A tracklist export is far smaller. Check that this is the right file.",
    ),
    export.TOO_MANY_ROWS: (
        "The tracklist has too many rows.",
        "Check the tracklist on its page, then export it again.",
    ),
    export.FIELD_TOO_LONG: (
        "A field of the tracklist is too long.",
        "Check the tracklist on its page, then export it again.",
    ),
    # Not only the bookmarklet's exports are read: a CUE sheet is too (#241).
    export.NOT_AN_EXPORT: (
        "This is not a tracklist Boardtape can read.",
        "Boardtape reads a tracklist exported with its bookmarklet, as the file it downloads "
        "or the text it copies, and a CUE sheet. Check that this is the right file.",
    ),
    export.DAMAGED: (
        "The tracklist is damaged: it was cut short or changed on its way here.",
        "Export the tracklist again with the Boardtape bookmarklet.",
    ),
    export.INVALID: (
        "The tracklist breaks a rule Boardtape checks.",
        "Check the tracklist on its page, then export it again.",
    ),
}


def _sentence(text: str) -> str:
    text = text.strip()
    if not text:
        return ""
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?")) else f"{text}."


def _refused(reason: str, detail: str, *, field: str = "content") -> ValidationFailed:
    """A refusal that says which limit or rule the draft broke (ING-10)."""
    headline, hint = _REFUSALS.get(reason, _REFUSALS[export.INVALID])
    code = f"tracklist.{reason if reason in _REFUSALS else export.INVALID}"
    detail = redact(detail)
    return ValidationFailed(
        f"{headline} {_sentence(detail)}".strip(),
        code=code,
        hint=hint,
        fields=[FieldError(location="body", field=field, message=detail, code=code)],
    )


def _document(draft: TracklistDraft) -> ImportPayload:
    """The draft's document, checked for size (SEC-4)."""
    content: bytes | None = None
    size = 0
    if draft.content is not None:
        try:
            content = base64.b64decode(draft.content, validate=True)
        except (binascii.Error, ValueError):
            raise ValidationFailed(
                "The draft's content is not base64.",
                fields=[
                    FieldError(
                        location="body",
                        field="content",
                        message="Not base64.",
                        code="base64_invalid",
                    )
                ],
            ) from None
        size += len(content)
    if draft.data is not None:
        try:
            size += len(json.dumps(draft.data, ensure_ascii=False, separators=(",", ":")).encode())
        except (RecursionError, ValueError):
            raise _refused(export.DAMAGED, "It is nested too deeply.", field="data") from None
    if size > MAX_DOCUMENT_BYTES:
        raise _refused(
            export.TOO_LARGE,
            f"It is {size:,} bytes, and the limit is {MAX_DOCUMENT_BYTES:,} bytes (2 MiB).",
            field="content" if content is not None else "data",
        )
    return ImportPayload(
        filename=draft.filename,
        media_type=draft.media_type,
        content=content,
        data=draft.data,
    )


def _looks_like(payload: ImportPayload) -> str | None:
    """What a document no importer read seems to be: damaged, not an export, or unknown.

    ``None`` when it looks like a sound export, so the reason lies elsewhere.
    """
    doc = payload.data
    if doc is None and payload.content is not None:
        try:
            text = payload.content.decode("utf-8-sig")
        except UnicodeDecodeError:
            return export.NOT_AN_EXPORT
        if not text.lstrip().startswith(("{", "[")):
            return export.NOT_AN_EXPORT
        try:
            doc = json.loads(text)
        except (ValueError, RecursionError):
            return export.DAMAGED  # JSON, cut short or changed on the way
    if isinstance(doc, dict) and doc.get("schema") in export.SCHEMA_IDS:
        return None
    return export.NOT_AN_EXPORT


def _not_read(error: TracklistImporterMissing, request: ImportRequest) -> ApiError:
    """Why no importer read the draft: in the operator's terms where it can tell (ING-10)."""
    looks = _looks_like(request.payload)
    if looks == export.DAMAGED:
        return _refused(looks, "It is not complete JSON.")
    if looks == export.NOT_AN_EXPORT and request.importer is None and request.instance_id is None:
        return _refused(looks, "No setlist provider set up reads it.")
    return ValidationFailed.from_error(error)


# ------------------------------------------------------------------ reading a draft


def _call_logger(provider: str) -> logging.Logger:
    """The importer's logger for a draft: redacted, as an instance's is (SEC-7)."""
    logger = logging.Logger(f"{PLUGIN_LOGGER.name}.setlist.{provider}.draft")
    logger.parent = PLUGIN_LOGGER
    logger.addFilter(RedactingFilter())
    return logger


async def _run(
    importer: SetlistImporter, provider: str, payload: ImportPayload, services: Services
) -> list[SetlistCandidate]:
    """Run the importer on a draft, with no transaction open, and check what it found."""
    try:
        with tempfile.TemporaryDirectory(prefix="boardtape-tracklist-draft-") as workdir:
            context = CallContext(
                f"tracklist-draft-{provider}", Path(workdir), _call_logger(provider)
            )
            async with asyncio.timeout(IMPORT_TIMEOUT):
                found = await importer.import_(payload, context)
    except TimeoutError:
        raise ApiError(
            f"The {provider} setlist provider did not read the tracklist within "
            f"{IMPORT_TIMEOUT:g} seconds.",
            hint="Try again.",
            code="tracklist.importer_timeout",
            status_code=503,
            retryable=True,
        ) from None
    except PluginError as exc:
        cause = exc.__cause__
        if isinstance(cause, export.TracklistError):
            raise _refused(cause.reason, str(cause)) from None
        raise ValidationFailed(
            redact(exc.message),
            code=exc.code,
            hint=redact(exc.hint) if exc.hint else None,
        ) from None
    except Exception as exc:  # a plugin's bug: refuse the draft, never a 500
        log.warning("setlist importer %s failed on a draft: %s", provider, type(exc).__name__)
        raise ValidationFailed(
            f"The {provider} setlist provider failed to read the tracklist.",
            code="tracklist.import_failed",
            hint="This is a bug in the plugin: report it to its authors.",
        ) from None
    try:
        candidates = [load_stored(SetlistCandidate, c.model_dump(mode="json")) for c in found]
    except (AttributeError, TypeError, ValidationError) as exc:
        first = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        raise _refused(export.INVALID, first) from None
    if not candidates:
        raise ValidationFailed(
            f"The {provider} setlist provider found no tracklist in this.",
            code="setlist.empty_payload",
            hint="Check the file, then try again.",
        )
    return candidates


@dataclass(frozen=True)
class _Read:
    """A draft, read: what the import job would be asked, what it holds, and its target."""

    request: ImportRequest
    provider: str
    candidates: list[SetlistCandidate]
    target: Target


async def _read(
    db: AsyncSession, services: Services, library_id: int, draft: TracklistDraft
) -> _Read:
    """Read a draft with the rules the import job applies. Commits ``db`` before the importer."""
    library = await db.get(Library, library_id)
    if library is None:
        raise NotFound(f"There is no library {library_id}.")
    request = ImportRequest(
        payload=_document(draft),
        importer=draft.importer,
        instance_id=draft.instance_id,
        performance_id=draft.performance_id,
        url=draft.url,
    )
    try:
        importer, provider = await find_importer(services, db, request)
    except TracklistImporterMissing as exc:
        raise _not_read(exc, request) from None
    await db.commit()  # no transaction while the importer runs (rule 12)
    candidates = await _run(importer, provider, request.payload, services)
    target = await resolve_target(services, db, request, candidates, library_id)
    return _Read(request=request, provider=provider, candidates=candidates, target=target)


# ------------------------------------------------------------------ the answer


def _named(ref: Any) -> NamedRecording | None:
    if ref is None:
        return None
    return NamedRecording(source=ref.source, kind=ref.kind, id=ref.id, url=ref.url)


async def _target_out(db: AsyncSession, target: Target) -> TracklistTarget:
    performance: PerformanceRef | None = None
    if target.performance_id is not None:
        row = await db.get(Performance, target.performance_id)
        if row is not None:
            performance = PerformanceRef(id=row.id, state=row.state, title=row.title)
    return TracklistTarget(
        performance=performance,
        adds_recording=_named(target.adds) if performance is None else None,
        reason=target.message if performance is None and target.adds is None else None,
    )


async def _duration_ms(db: AsyncSession, performance_id: int | None) -> int | None:
    """The length of the performance's recording, once it is known."""
    if performance_id is None:
        return None
    return await db.scalar(
        select(Recording.duration_ms)
        .where(
            Recording.performance_id == performance_id,
            Recording.duration_ms.is_not(None),
            Recording.duration_ms > 0,
        )
        .order_by(Recording.id)
        .limit(1)
    )


def _hms(frames: int) -> str:
    return format_hms(frames // FRAMES_PER_SECOND)


def _unplanned(group: Group, end_seconds: float) -> str:
    """Why a group is in no chapter when the tracklist gives none, as ``plan_chapters`` says it."""
    if group.seconds is None:
        if group.dropped is not None:
            return group.dropped
        if group.invalid:
            return f"unparseable timestamp {group.raw_timestamp!r}"
        return "no timestamp"
    # With no chapter kept, a timed group can only be at or past the end.
    return f"beyond end {_hms(to_frames(group.seconds))} >= {_hms(to_frames(end_seconds))}"


def _plan(candidate: SetlistCandidate, duration_ms: int | None) -> tuple[DraftPlan, list[DraftRow]]:
    """The chapter plan a tracklist gives, and each of its rows' part in it (ING-8)."""
    groups = group_entries(candidate.entries, candidate.times)
    end = duration_ms / 1000 if duration_ms else _OPEN_END_SECONDS
    outcomes: Sequence[CueTrack | Skipped]
    chapters: list[PlannedChapter] = []
    try:
        plan = plan_chapters(groups, end)
    except PlanError as exc:
        outcomes = [Skipped(g.display, _unplanned(g, end)) for g in groups]
        reason: str | None = f"The tracklist gives no chapters: {exc}."
    else:
        outcomes = plan.entries
        reason = None
        chapters = [
            PlannedChapter(
                number=t.number,
                performer=t.performer,
                title=t.title,
                start_ms=round(t.start * 1000),
            )
            for t in plan.tracks
        ]
    times: dict[int, EntryTime] = {t.position: t for t in candidate.times}
    rows: list[DraftRow] = []
    by_position: dict[int, DraftRow] = {}
    for group, outcome in zip(groups, outcomes, strict=True):
        head = group.entries[0]
        for entry in group.entries:
            time = times.get(entry.position)
            warnings: list[str] = []
            if time is not None and time.start_ms is None and time.raw:
                warnings.append(f"Its timecode {time.raw!r} could not be read.")
            is_head = entry is head
            if is_head and entry.parent_position is not None:
                warnings.append(
                    "It is marked as played with the row before it, but that row is not its "
                    "head, so it is a chapter of its own."
                )
            if isinstance(outcome, Skipped):
                status, chapter, skip_reason = "skipped", None, outcome.reason
            else:
                status = "chapter" if is_head else "merged"
                chapter, skip_reason = outcome.number, None
            merged_because: str | None = None
            if not is_head:
                merged_because = "with" if entry.parent_position is not None else "same_time"
            row = DraftRow(
                position=entry.position,
                number=entry.number,
                kind=entry.kind,
                artist=entry.track.artist,
                title=entry.track.title,
                version=entry.track.version,
                label=entry.track.label,
                timecode=time.raw if time is not None else None,
                start_ms=time.start_ms if time is not None else None,
                status=status,
                chapter=chapter,
                merged_into=None if is_head else head.position,
                merged_because=merged_because,
                skip_reason=skip_reason,
                warnings=warnings,
            )
            by_position[entry.position] = row
    rows = [by_position[e.position] for e in candidate.entries if e.position in by_position]
    return (
        DraftPlan(
            available=reason is None, reason=reason, duration_ms=duration_ms, chapters=chapters
        ),
        rows,
    )


def draft_tracklist(candidate: SetlistCandidate, duration_ms: int | None) -> DraftTracklist:
    """A tracklist's rows and the chapter plan it gives (ING-8); the chapter editor's too (5.7)."""
    plan, rows = _plan(candidate, duration_ms)
    return DraftTracklist(
        provider=candidate.provider,
        provider_ref=candidate.provider_ref,
        title=candidate.title,
        performer=candidate.performer,
        source_url=candidate.source_url,
        extracted_at=candidate.extracted_at,
        recording=_named(candidate.recording),
        row_count=len(candidate.entries),
        timed_rows=timed_rows(candidate),
        timed=timed_rows(candidate) > 0,
        rows=rows,
        plan=plan,
    )


# ------------------------------------------------------------------ fewer chapters (SET-2)


def _chapter_count(candidate: SetlistCandidate, duration_ms: int | None) -> int:
    return len(_plan(candidate, duration_ms)[0].chapters)


async def _fewer_chapters(
    db: AsyncSession,
    performance_id: int | None,
    candidates: Sequence[SetlistCandidate],
    duration_ms: int | None,
) -> FewerChapters | None:
    """The question SET-2 asks before an import gives fewer chapters, if it applies."""
    if performance_id is None or not candidates:
        return None
    first = candidates[0]  # the one the import makes active
    active = await replaced_active(db, performance_id, first)
    if active is None:
        return None
    try:
        stored = load_stored(SetlistCandidate, active.candidate)
    except ValidationError:
        return None  # an active tracklist that cannot be read has no count to compare
    active_chapters = _chapter_count(stored, duration_ms)
    import_chapters = _chapter_count(first, duration_ms)
    if import_chapters >= active_chapters:
        return None
    return FewerChapters(
        import_chapters=import_chapters,
        active_chapters=active_chapters,
        active_tracklist_id=active.id,
        active_origin=active.origin,
        active_provider=active.provider,
    )


def _chapters(n: int) -> str:
    return f"{n} chapter" if n == 1 else f"{n} chapters"


async def _check_answer(
    db: AsyncSession,
    performance_id: int | None,
    answer: FewerChaptersAnswer | None,
    question: FewerChapters | None,
) -> None:
    """Refuse a submission whose question is unanswered, or answered about another tracklist."""
    if answer is not None:
        active_id: int | None = None
        if performance_id is not None:
            active_id = await db.scalar(
                select(Tracklist.id).where(
                    Tracklist.performance_id == performance_id, Tracklist.is_active.is_(True)
                )
            )
        if active_id != answer.active_tracklist_id:
            raise Conflict(
                "The performance's active tracklist changed since the tracklist was previewed.",
                code="tracklist.active_changed",
                hint="Look at the preview again, then choose which tracklist to keep active.",
            )
        return
    if question is not None:
        raise Conflict(
            f"This tracklist gives {_chapters(question.import_chapters)}, and the "
            f"performance's active tracklist gives {_chapters(question.active_chapters)}.",
            code="tracklist.fewer_chapters",
            hint="Choose whether to keep the active tracklist or to use this one, then "
            "confirm again.",
        )


# ------------------------------------------------------------------ submissions


async def _same_import(db: AsyncSession, library_id: int, dedupe_key: str) -> Job | None:
    """The same draft's import, if it is queued, running or succeeded (ING-12).

    One that succeeded counts only while its performance is still there.
    """
    jobs = await db.scalars(
        select(Job)
        .where(
            Job.kind == IMPORT,
            Job.library_id == library_id,
            Job.dedupe_key == dedupe_key,
            Job.status.in_((JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.SUCCEEDED)),
        )
        .order_by(Job.id.desc())
        .limit(1)
    )
    job = jobs.first()
    if job is None:
        return None
    if job.status != JobStatus.SUCCEEDED:
        return job
    performance_id = (job.result or {}).get("performance_id")
    if not isinstance(performance_id, int):
        return None
    state = await db.scalar(select(Performance.state).where(Performance.id == performance_id))
    if state is None or state == PerformanceState.DELETED:
        return None  # it was removed since: import the draft again
    return job


# ------------------------------------------------------------------ the routes


@router.post(
    "/libraries/{library_id}/ingest/tracklists/preview",
    operation_id="ingest_tracklists_preview",
    dependencies=[require(INGEST_PREVIEW, library_in_path)],
)
async def preview_tracklist(
    library_id: LibraryId, draft: TracklistDraft, db: DbSession, pipeline: PipelineDep
) -> TracklistPreview:
    """What a draft holds and the chapters it gives (ING-8). Stores and queues nothing."""
    read = await _read(db, pipeline.services, library_id, draft)
    target = await _target_out(db, read.target)
    duration_ms = await _duration_ms(db, read.target.performance_id)
    question = await _fewer_chapters(db, read.target.performance_id, read.candidates, duration_ms)
    await db.commit()  # nothing was written: end the transaction and its lock
    return TracklistPreview(
        library_id=library_id,
        importer=read.provider,
        target=target,
        tracklists=[draft_tracklist(c, duration_ms) for c in read.candidates],
        fewer_chapters=question,
    )


@router.post(
    "/libraries/{library_id}/ingest/tracklists",
    status_code=202,
    operation_id="ingest_tracklists_submit",
)
async def submit_tracklist(
    library_id: LibraryId,
    draft: TracklistDraft,
    actor: Annotated[Actor, require(INGEST_ADD, library_in_path)],
    db: DbSession,
    pipeline: PipelineDep,
    backend: JobBackendDep,
) -> TracklistSubmitted:
    """Check a draft again and queue its import (ING-11, ING-12).

    Idempotent: the same draft sent again returns the same job and queues
    nothing while that job is queued, running or has succeeded (API-5). A
    draft that gives fewer chapters than the active tracklist needs the
    operator's answer first (SET-2): see the module docstring.
    """
    read = await _read(db, pipeline.services, library_id, draft)
    target = read.target
    if target.performance_id is None and target.adds is None:
        message = target.message or "The tracklist's performance is not in the library."
        raise ValidationFailed(
            message,
            code="tracklist.no_performance",
            hint="Pick the performance it is for, or enter its recording's address.",
            fields=[
                FieldError(
                    location="body",
                    field="performance_id",
                    message=message,
                    code="tracklist.no_performance",
                )
            ],
        )
    answer = draft.fewer_chapters
    request = read.request
    if answer is not None:
        request = request.model_copy(update={"fewer_chapters": answer.choice})
    spec = import_spec(request, library_id=library_id, created_by=actor.user_id)
    assert spec.dedupe_key is not None
    # The same draft sent again is the same import, whatever it has changed since (ING-12).
    done = await _same_import(db, library_id, spec.dedupe_key)
    if done is None:
        duration_ms = await _duration_ms(db, target.performance_id)
        question = await _fewer_chapters(db, target.performance_id, read.candidates, duration_ms)
        await _check_answer(db, target.performance_id, answer, question)
    target_out = await _target_out(db, target)
    await db.commit()  # the backend queues on a connection of its own
    if done is not None:
        return TracklistSubmitted(
            library_id=library_id,
            job=JobSummary.of(record_of(done)),
            queued=False,
            target=target_out,
        )
    enqueued = await backend.enqueue(spec)
    return TracklistSubmitted(
        library_id=library_id,
        job=JobSummary.of(enqueued.job),
        queued=enqueued.created,
        target=target_out,
    )
