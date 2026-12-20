# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A performance's tracklists: the list, the switch, and the chapter editor's (SET-1 to SET-7).

- ``GET /api/v1/performances/{performance_id}/tracklists``: its tracklists,
  the active one first, then newest first, each with its provider, when it
  was imported, its row count and whether its rows are timed (SET-1); and
  whether the operator has chosen the active one (``tracklist_chosen``).
- ``POST /api/v1/performances/{performance_id}/tracklists/{tracklist_id}/activate``:
  make that tracklist the active one, as the operator's choice. It then stays
  active whatever is imported later, until the operator chooses another
  (SET-2, PD-6). When the active tracklist changes, a republish is requested
  (PIPE-4, ``boardtape.pipeline.republish``), and the answer names the job
  that will carry it, if one had to be queued. Activating the tracklist that
  is already active records the choice and queues nothing. Idempotent.


The chapter editor (work package 5.7, SET-4 to SET-7):

- ``GET /api/v1/performances/{performance_id}/tracklists/{tracklist_id}``:
  one tracklist with its rows, and the chapter plan it gives the recording,
  in the shape of the Ingest preview (``DraftTracklist``), so the editor and
  Ingest show the planner's answer the same way (SET-6).
- ``POST .../tracklists/{tracklist_id}/edits/preview``: the plan an edit of
  that tracklist would give, and what is wrong with its rows (SET-5, SET-6).
  It stores nothing and queues nothing. Rows that would be refused on saving
  are planned as they are, so the plan shows what the planner does with them
  (skipped, and why), and ``problems`` names each one.
- ``POST .../tracklists/{tracklist_id}/edits``: save the edit (SET-7): a new
  tracklist, origin ``edit``, whose ``edited_from_id`` is the one edited,
  which is kept. The edit becomes active as the operator's choice (PD-6), and
  a republish is requested (PIPE-4). Saving the same edit again finds the
  tracklist it saved and queues nothing. An edit with any problem is refused
  with ``422 tracklist.edit_invalid``, each problem a field error on its row
  (``rows.<n>.timecode``).

**An edit** is the edited tracklist's header (provider, title, performer,
recording) with the operator's rows in their order: each a timecode, an
artist and a title (SET-4). A row that is one of the original's
(``from_position``) keeps its kind, number, version, label and identifiers,
and whether it is played with the row before it (``w/``), now with the row
before it in the edit; one whose timecode still reads as the original's
keeps that timing, its source and its confidence. A new or retimed time is
the operator's (``TimingSource.MANUAL``). A blank timecode, or a marker for
none such as ``?`` (as the importer reads one), is no timing: the row is
skipped in the plan and appears in the CUE file as skipped (SET-8).

**The rules** (SET-5), the same as the editor applies as the operator types
(``web/src/lib/timecode.ts``): a timecode must read as ``H:MM:SS``,
``MM:SS`` or seconds; it must start before the end of the recording, once its
length is known; and it must not be earlier than the timed row before it.
Times are compared as the planner compares them, in CUE frames. Beyond those,
at most ``MAX_GROUP_ROWS`` rows may share one chapter, the importer's bound
on a chapter's title.

**Transactions.** The switch and the save commit before they request the
republish, which queues on connections of its own (``api.deps``,
*Transactions on SQLite*).

**Authorization.** All are on the performance's library: the list, a
tracklist and an edit's preview are ``performances.read``, as the
performance's page, which shows the same tracklists; the switch is
``tracklists.activate`` and the save ``tracklists.edit``, and both are
audited. A missing performance, or a tracklist that is not the
performance's, is ``404 http.not_found``.
"""

# No ``from __future__ import annotations``: FastAPI reads these signatures.

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Final

from fastapi import APIRouter, Path
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from boardtape_sdk import (
    EntryKind,
    EntryTime,
    SetlistCandidate,
    SetlistEntry,
    TimingSource,
    TrackRef,
)

from ...auth import audit
from ...auth.authorize import PERFORMANCES_READ, TRACKLISTS_ACTIVATE, TRACKLISTS_EDIT, Actor
from ...builtin.setlist_1001tl.parser import MAX_GROUP_ROWS, MAX_TEXT_CHARS, MAX_TRACKS
from ...chapters.planner import group_entries
from ...chapters.timecode import (
    FRAMES_PER_SECOND,
    TimecodeError,
    format_hms,
    parse_timestamp,
    to_frames,
)
from ...db.models import Performance, Recording, Tracklist, TracklistOrigin
from ...pipeline.tracklists import choose_tracklist, store_tracklists
from ..deps import DbSession, require
from ..errors import FieldError, NotFound, ValidationFailed
from .events import JobSummary
from .ingest import PipelineDep
from .ingest_tracklists import DraftTracklist, draft_tracklist
from .performances import TracklistOut, performance_resource

__all__ = [
    "EditPreview",
    "EditedRow",
    "TracklistActivated",
    "TracklistDetail",
    "TracklistEdit",
    "TracklistEdited",
    "Tracklists",
    "router",
]

router = APIRouter(prefix="/performances", tags=["tracklists"])

PerformanceId = Annotated[int, Path(description="The performance's id.")]
TracklistId = Annotated[int, Path(description="The tracklist's id.")]


class Tracklists(BaseModel):
    """A performance's tracklists (SET-1)."""

    performance_id: int
    tracklist_chosen: bool = Field(
        description="Whether the operator chose the active tracklist; if not, SET-2's order did."
    )
    tracklists: list[TracklistOut] = Field(description="The active one first, then newest first.")


class TracklistActivated(Tracklists):
    """The tracklists once one was made active, and the republish it requested."""

    republish: JobSummary | None = Field(
        description="The job that will publish the change: a plan, or a republish waiting on "
        "the performance's running chain. Null when no job had to be queued: nothing changed, "
        "the chain is not queued yet or is held by a cancel, or the performance is deleted."
    )


#: The most rows an edit may hold: the importer's bound on a tracklist.
MAX_ROWS: Final = MAX_TRACKS
#: The longest artist, title or timecode an edited row may hold, in characters.
MAX_FIELD: Final = MAX_TEXT_CHARS

EditText = Annotated[str, StringConstraints(max_length=MAX_FIELD)] | None


class EditedRow(BaseModel):
    """One row of an edited tracklist, as the chapter editor holds it (SET-4)."""

    from_position: int | None = Field(
        default=None,
        ge=0,
        description="The position of the edited tracklist's row this row is, if it is one: its "
        "kind, number, version, label and whether it is played with the row before it are "
        "kept. Null for a row the operator added.",
    )
    timecode: EditText = Field(
        default=None,
        description="H:MM:SS, MM:SS or seconds; blank or null for a row with no timing.",
    )
    artist: EditText = None
    title: EditText = None


class TracklistEdit(BaseModel):
    """An edit of a tracklist: every row, in order (SET-4)."""

    rows: list[EditedRow] = Field(min_length=1, max_length=MAX_ROWS)


class TracklistDetail(BaseModel):
    """One tracklist, its rows and the chapter plan it gives the recording (SET-4, SET-6)."""

    tracklist: TracklistOut
    content: DraftTracklist = Field(
        description="Its rows and plan, as the Ingest preview gives them."
    )


class EditPreview(BaseModel):
    """The plan an edit would give, and what is wrong with its rows (SET-5, SET-6)."""

    tracklist_id: int = Field(description="The tracklist edited.")
    content: DraftTracklist = Field(
        description="The edit's rows and the chapter plan they give, as they are: a row with a "
        "problem is planned as the planner takes it, usually skipped."
    )
    problems: list[FieldError] = Field(
        description="Each problem that saving would refuse, on its row "
        "(rows.<n>.timecode or rows.<n>.from_position). Empty when the edit can be saved."
    )


class TracklistEdited(TracklistActivated):
    """The tracklists once an edit was saved and made active, and the republish it requested."""

    tracklist_id: int = Field(description="The edit's tracklist.")
    added: bool = Field(
        description="False when the same edit had been saved before, and was found."
    )


def _out(tracklist: Tracklist) -> TracklistOut:
    return TracklistOut(
        id=tracklist.id,
        provider=tracklist.provider,
        provider_ref=tracklist.provider_ref,
        origin=tracklist.origin,
        is_active=tracklist.is_active,
        row_count=tracklist.row_count,
        timed=tracklist.timed,
        recording_id=tracklist.recording_id,
        edited_from_id=tracklist.edited_from_id,
        created_at=tracklist.created_at,
    )


async def _tracklists(db: AsyncSession, performance_id: int) -> Tracklists:
    performance = await db.get(Performance, performance_id)
    if performance is None:
        raise NotFound(f"There is no performance {performance_id}.")
    rows = await db.scalars(
        select(Tracklist)
        .where(Tracklist.performance_id == performance_id)
        .order_by(Tracklist.is_active.desc(), Tracklist.created_at.desc(), Tracklist.id.desc())
    )
    return Tracklists(
        performance_id=performance_id,
        tracklist_chosen=performance.tracklist_chosen,
        tracklists=[_out(t) for t in rows],
    )


@router.get(
    "/{performance_id}/tracklists",
    operation_id="tracklists_list",
    dependencies=[require(PERFORMANCES_READ, performance_resource)],
)
async def list_tracklists(performance_id: PerformanceId, db: DbSession) -> Tracklists:
    """A performance's tracklists, the active one first (SET-1)."""
    return await _tracklists(db, performance_id)


@router.post(
    "/{performance_id}/tracklists/{tracklist_id}/activate",
    operation_id="tracklists_activate",
)
async def activate_tracklist(
    performance_id: PerformanceId,
    tracklist_id: TracklistId,
    actor: Annotated[Actor, require(TRACKLISTS_ACTIVATE, performance_resource)],
    db: DbSession,
    pipeline: PipelineDep,
) -> TracklistActivated:
    """Make a tracklist the active one, as the operator's choice (SET-2, PD-6, PIPE-4)."""
    library_id = await db.scalar(
        select(Performance.library_id).where(Performance.id == performance_id)
    )
    changed = await choose_tracklist(db, performance_id, tracklist_id)
    if changed is None or library_id is None:
        raise NotFound(f"Performance {performance_id} has no tracklist {tracklist_id}.")
    await audit.record(
        db,
        actor,
        TRACKLISTS_ACTIVATE,
        audit.Target("tracklist", tracklist_id, library_id=library_id),
        details={"performance_id": performance_id, "changed": changed},
    )
    await db.commit()  # the republish queues on connections of its own
    republish = (
        await pipeline.republish(performance_id, created_by=actor.user_id) if changed else None
    )
    listed = await _tracklists(db, performance_id)
    return TracklistActivated(
        **listed.model_dump(),
        republish=JobSummary.of(republish) if republish is not None else None,
    )


# ------------------------------------------------------------------ the chapter editor


async def _tracklist(db: AsyncSession, performance_id: int, tracklist_id: int) -> Tracklist:
    tracklist = await db.get(Tracklist, tracklist_id)
    if tracklist is None or tracklist.performance_id != performance_id:
        raise NotFound(f"Performance {performance_id} has no tracklist {tracklist_id}.")
    return tracklist


def _candidate(tracklist: Tracklist) -> SetlistCandidate:
    try:
        return SetlistCandidate.model_validate(tracklist.candidate)
    except ValidationError:
        raise ValidationFailed(
            f"Tracklist {tracklist.id} could not be read.",
            code="tracklist.unreadable",
            hint="Import the tracklist again.",
        ) from None


async def _duration_ms(db: AsyncSession, tracklist: Tracklist) -> int | None:
    """The recording's length, chosen as the performance's page chooses it (ARC-3)."""
    recordings = list(
        await db.scalars(
            select(Recording)
            .where(Recording.performance_id == tracklist.performance_id)
            .order_by(Recording.id)
        )
    )
    known = [r for r in recordings if r.duration_ms is not None and r.duration_ms > 0]
    own = next((r for r in known if r.id == tracklist.recording_id), None)
    chosen = own or next(iter(known), None)
    return chosen.duration_ms if chosen is not None else None


@dataclass(frozen=True)
class _Edit:
    """An edit, built: the tracklist it gives, and what saving would refuse."""

    candidate: SetlistCandidate
    problems: list[FieldError]


def _text(value: str | None) -> str | None:
    value = (value or "").strip()
    return value or None


def _problem(index: int, field: str, message: str, code: str) -> FieldError:
    return FieldError(location="body", field=f"rows.{index}.{field}", message=message, code=code)


def _build(original: SetlistCandidate, rows: Sequence[EditedRow], duration_ms: int | None) -> _Edit:
    """The tracklist an edit gives, and its problems (SET-5). See the module docstring."""
    entries_by_position = {e.position: e for e in original.entries}
    times_by_position = {t.position: t for t in original.times}
    end_frames = to_frames(duration_ms / 1000) if duration_ms else None
    problems: list[FieldError] = []
    entries: list[SetlistEntry] = []
    times: list[EntryTime] = []
    head: int | None = None
    previous_frames: int | None = None
    for index, row in enumerate(rows):
        source = None
        if row.from_position is not None:
            source = entries_by_position.get(row.from_position)
            if source is None:
                problems.append(
                    _problem(
                        index,
                        "from_position",
                        f"The tracklist has no row {row.from_position}.",
                        "tracklist.unknown_row",
                    )
                )
        track = source.track if source is not None else TrackRef()
        is_with = source is not None and source.parent_position is not None and head is not None
        entries.append(
            SetlistEntry(
                position=index,
                number=source.number if source is not None else None,
                kind=source.kind if source is not None else EntryKind.TRACK,
                parent_position=head if is_with else None,
                track=TrackRef(
                    artist=_text(row.artist),
                    title=_text(row.title),
                    version=track.version,
                    label=track.label,
                    isrc=track.isrc,
                    mbid=track.mbid,
                ),
            )
        )
        if not is_with:
            head = index

        raw = _text(row.timecode)
        if raw is None:
            continue
        try:
            seconds = parse_timestamp(raw)
        except TimecodeError:
            seconds = None
        else:
            if seconds is None:  # a marker for "no timecode", such as "?" or "[?]"
                continue
        if seconds is None:
            problems.append(
                _problem(
                    index,
                    "timecode",
                    f"{raw!r} is not a timecode. Use H:MM:SS, MM:SS or seconds.",
                    "timecode.unreadable",
                )
            )
            times.append(EntryTime(position=index, start_ms=None, raw=raw))
            continue
        start_ms = round(seconds * 1000)
        kept = times_by_position.get(source.position) if source is not None else None
        if kept is not None and kept.start_ms == start_ms:
            times.append(kept.model_copy(update={"position": index}))
        else:
            times.append(
                EntryTime(position=index, start_ms=start_ms, raw=raw, source=TimingSource.MANUAL)
            )
        frames = to_frames(seconds)
        if end_frames is not None and frames >= end_frames:
            problems.append(
                _problem(
                    index,
                    "timecode",
                    f"{raw} is not before the end of the recording, at "
                    f"{format_hms(end_frames // FRAMES_PER_SECOND)}.",
                    "timecode.beyond_end",
                )
            )
        elif previous_frames is not None and frames < previous_frames:
            problems.append(
                _problem(
                    index,
                    "timecode",
                    f"{raw} is earlier than the timed row before it.",
                    "timecode.out_of_order",
                )
            )
        else:
            previous_frames = frames

    candidate = SetlistCandidate(
        provider=original.provider,
        provider_ref=original.provider_ref,
        title=original.title,
        performer=original.performer,
        source_url=original.source_url,
        recording=original.recording,
        extracted_at=original.extracted_at,
        entries=tuple(entries),
        times=tuple(times),
    )
    for group in group_entries(candidate.entries, candidate.times):
        if len(group.entries) > MAX_GROUP_ROWS:
            problems.append(
                _problem(
                    group.entries[MAX_GROUP_ROWS].position,
                    "timecode",
                    f"More than {MAX_GROUP_ROWS} rows would share one chapter.",
                    "tracklist.group_too_large",
                )
            )
    return _Edit(candidate=candidate, problems=problems)


@router.get(
    "/{performance_id}/tracklists/{tracklist_id}",
    operation_id="tracklists_read",
    dependencies=[require(PERFORMANCES_READ, performance_resource)],
)
async def read_tracklist(
    performance_id: PerformanceId, tracklist_id: TracklistId, db: DbSession
) -> TracklistDetail:
    """One tracklist, its rows and the chapter plan it gives (SET-4, SET-6)."""
    tracklist = await _tracklist(db, performance_id, tracklist_id)
    duration_ms = await _duration_ms(db, tracklist)
    return TracklistDetail(
        tracklist=_out(tracklist),
        content=draft_tracklist(_candidate(tracklist), duration_ms),
    )


@router.post(
    "/{performance_id}/tracklists/{tracklist_id}/edits/preview",
    operation_id="tracklists_preview_edit",
    dependencies=[require(PERFORMANCES_READ, performance_resource)],
)
async def preview_edit(
    performance_id: PerformanceId, tracklist_id: TracklistId, edit: TracklistEdit, db: DbSession
) -> EditPreview:
    """The plan an edit would give, and its problems (SET-5, SET-6). Stores nothing."""
    tracklist = await _tracklist(db, performance_id, tracklist_id)
    duration_ms = await _duration_ms(db, tracklist)
    original = _candidate(tracklist)
    await db.commit()  # nothing is written: end the transaction and its lock
    built = _build(original, edit.rows, duration_ms)
    return EditPreview(
        tracklist_id=tracklist_id,
        content=draft_tracklist(built.candidate, duration_ms),
        problems=built.problems,
    )


@router.post(
    "/{performance_id}/tracklists/{tracklist_id}/edits",
    operation_id="tracklists_save_edit",
)
async def save_edit(
    performance_id: PerformanceId,
    tracklist_id: TracklistId,
    edit: TracklistEdit,
    actor: Annotated[Actor, require(TRACKLISTS_EDIT, performance_resource)],
    db: DbSession,
    pipeline: PipelineDep,
) -> TracklistEdited:
    """Save an edit as a new, active tracklist, keep the original, and republish (SET-7)."""
    tracklist = await _tracklist(db, performance_id, tracklist_id)
    built = _build(_candidate(tracklist), edit.rows, await _duration_ms(db, tracklist))
    if built.problems:
        raise ValidationFailed(
            "The edit has rows to correct before it can be saved.",
            code="tracklist.edit_invalid",
            hint="Correct the rows marked, then save again.",
            fields=built.problems,
        )
    stored = await store_tracklists(
        db,
        performance_id=performance_id,
        recording_id=tracklist.recording_id,
        candidates=[built.candidate],
        origin=TracklistOrigin.EDIT,
        created_by=actor.user_id,
    )
    (edit_id,) = stored.tracklist_ids
    if stored.added:
        saved = await db.get(Tracklist, edit_id)
        assert saved is not None
        saved.edited_from_id = tracklist_id
    chosen = await choose_tracklist(db, performance_id, edit_id)
    changed = stored.active_changed or bool(chosen)
    await audit.record(
        db,
        actor,
        TRACKLISTS_EDIT,
        audit.Target("tracklist", edit_id, library_id=tracklist.library_id),
        details={
            "performance_id": performance_id,
            "edited_from_id": tracklist_id,
            "added": stored.added > 0,
            "changed": changed,
        },
    )
    await db.commit()  # the republish queues on connections of its own
    republish = (
        await pipeline.republish(performance_id, created_by=actor.user_id) if changed else None
    )
    listed = await _tracklists(db, performance_id)
    return TracklistEdited(
        **listed.model_dump(),
        republish=JobSummary.of(republish) if republish is not None else None,
        tracklist_id=edit_id,
        added=stored.added > 0,
    )
