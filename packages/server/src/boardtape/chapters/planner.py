# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Chapter planning: merge concurrent setlist entries and validate them against audio.

Ported from the prototype's CUE builder. The input is now SDK setlist entries plus
per-recording entry times instead of raw tracklist rows, and a confidence threshold
lets callers drop estimated timings.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from boardtape_sdk import MAX_START_MS, EntryTime, SetlistEntry

from ..media.probe import Chapter
from .timecode import FRAMES_PER_SECOND, format_hms, to_frames

log = logging.getLogger(__name__)


class PlanError(ValueError):
    """The setlist cannot produce a usable chapter plan."""


# --------------------------------------------------------------------------- grouping


@dataclass
class Group:
    entries: list[SetlistEntry]
    seconds: float | None
    raw_timestamp: str | None
    invalid: bool = False
    confidence: float = 1.0
    #: Why a given timing was ignored (below the confidence threshold), if it was.
    dropped: str | None = None

    @property
    def performer(self) -> str:
        return self.entries[0].track.artist or "Unknown Artist"

    @property
    def credited(self) -> bool:
        """Whether the group's first entry names its artist."""
        return bool(self.entries[0].track.artist)

    @property
    def title(self) -> str:
        head = self.entries[0].track.title or "ID"
        return head + "".join(f" w/ {e.track.display}" for e in self.entries[1:])

    @property
    def display(self) -> str:
        return " w/ ".join(e.track.display for e in self.entries)


@dataclass(frozen=True)
class _Timing:
    seconds: float | None
    raw: str | None
    invalid: bool
    confidence: float
    dropped: str | None


def _timing(time: EntryTime | None, min_confidence: float) -> _Timing:
    if time is None:
        return _Timing(None, None, False, 1.0, None)
    if time.start_ms is None:
        return _Timing(None, time.raw, time.raw is not None, time.confidence, None)
    if not 0 <= time.start_ms <= MAX_START_MS:
        # EntryTime's own bound refuses this, so it was built without validation.
        # Never format the value: a large enough int cannot even become a string.
        raise PlanError(
            f"entry {time.position}: start time out of range (0 to {MAX_START_MS} ms is allowed)"
        )
    if time.confidence < min_confidence:
        # Treated as untimed, per entry, *before* merging: a confident entry at the
        # same frame must not be dropped together with a low-confidence one.
        reason = f"low confidence {time.confidence:.2f} < {min_confidence:.2f}"
        return _Timing(None, time.raw, False, time.confidence, reason)
    return _Timing(time.start_ms / 1000, time.raw, False, time.confidence, None)


def group_entries(
    entries: Sequence[SetlistEntry],
    times: Iterable[EntryTime] = (),
    *,
    min_confidence: float = 0.0,
) -> list[Group]:
    """Merge concurrent (``w/``) entries and same-timestamp entries into one group each.

    A ``w/`` entry joins the group holding its ``parent_position``; one whose parent
    is unknown is kept as a track of its own. Timings below ``min_confidence`` are
    ignored (the entry counts as untimed, and the plan says why). Raises
    :class:`PlanError` for a ``start_ms`` outside ``0`` to :data:`MAX_START_MS`,
    which only an EntryTime built without validation can hold.
    """
    index: dict[int, EntryTime] = {t.position: t for t in times}
    groups: list[Group] = []
    group_of: dict[int, Group] = {}
    for entry in entries:
        t = _timing(index.get(entry.position), min_confidence)
        if entry.parent_position is not None:
            parent = group_of.get(entry.parent_position)
            if parent is not None:
                parent.entries.append(entry)
                group_of[entry.position] = parent
                if parent.seconds is None and t.seconds is not None:
                    parent.seconds = t.seconds
                    parent.invalid = False
                    parent.confidence = t.confidence
                    parent.dropped = None
                continue
            log.warning(
                "entry %d: 'w/' entry whose parent %d is not before it; treating as a track",
                entry.position,
                entry.parent_position,
            )
        last = groups[-1] if groups else None
        if (
            last is not None
            and t.seconds is not None
            and last.seconds is not None
            and to_frames(t.seconds) == to_frames(last.seconds)
        ):
            last.entries.append(entry)
            group_of[entry.position] = last
            continue
        group = Group([entry], t.seconds, t.raw, t.invalid, t.confidence, t.dropped)
        groups.append(group)
        group_of[entry.position] = group
    return groups


# --------------------------------------------------------------------------- planning


@dataclass(frozen=True)
class CueTrack:
    number: int
    performer: str
    title: str
    start: float
    original: float
    #: False when no artist was named, and ``performer`` is only a placeholder.
    credited: bool = True


@dataclass(frozen=True)
class Skipped:
    display: str
    reason: str


@dataclass
class ChapterPlan:
    duration: float
    entries: list[CueTrack | Skipped] = field(default_factory=list)

    @property
    def tracks(self) -> list[CueTrack]:
        return [e for e in self.entries if isinstance(e, CueTrack)]

    @property
    def skipped(self) -> list[Skipped]:
        return [e for e in self.entries if isinstance(e, Skipped)]

    def chapters(self) -> list[Chapter]:
        """The MP4 chapters: ``Performer - Title``, or the title alone when no artist is named.

        A chapter of the source's that names no artist, such as ``Intro``, is
        published as it was, not as ``Unknown Artist - Intro``. The CUE sheet
        keeps its placeholder ``PERFORMER``.
        """
        tracks = self.tracks
        out = []
        for i, t in enumerate(tracks):
            end = tracks[i + 1].start if i + 1 < len(tracks) else self.duration
            title = f"{t.performer} - {t.title}" if t.credited else t.title
            out.append(Chapter(start=t.start, end=end, title=title))
        return out


def plan_chapters(
    groups: Sequence[Group],
    duration: float,
    max_tracks: int = 99,
    *,
    allow_empty: bool = False,
) -> ChapterPlan:
    """Validate groups against the real audio duration.

    Skips (keeping the reason for a ``REM SKIPPED`` line): missing, unparseable or
    low-confidence timestamps (see :func:`group_entries`), timestamps at or past the
    end of the audio, non-increasing timestamps, and anything beyond ``max_tracks``
    (0 = unlimited; note that CUE players only support 99). The first kept track
    always starts at 00:00:00 so the intro is seekable.

    When no group gives a track, raises :class:`PlanError`, unless
    ``allow_empty``: then the plan has no tracks and every group is skipped with
    its reason, as a tracklist with no usable timings is published (SET-8).

    Times in skip reasons are the frame-rounded ones the checks compared, so a
    timestamp that rounds up to the end reads ``0:30:00 >= 0:30:00``, never
    ``0:29:59 >= 0:30:00``. Raises ValueError for a negative ``max_tracks``.
    """
    if not math.isfinite(duration) or duration <= 0:
        raise PlanError(f"invalid audio duration {duration!r}")
    if max_tracks < 0:
        raise ValueError(f"max_tracks must be 0 (unlimited) or positive, got {max_tracks!r}")
    plan = ChapterPlan(duration=duration)
    end_frames = to_frames(duration)
    last_frames: int | None = None
    count = 0
    for g in groups:
        if g.seconds is None:
            if g.dropped is not None:
                reason = g.dropped
            elif g.invalid:
                reason = f"unparseable timestamp {g.raw_timestamp!r}"
            else:
                reason = "no timestamp"
            plan.entries.append(Skipped(g.display, reason))
            continue
        frames = to_frames(g.seconds)
        if frames >= end_frames:
            plan.entries.append(
                Skipped(
                    g.display,
                    f"beyond end {_hms(frames)} >= {_hms(end_frames)}",
                )
            )
            continue
        if last_frames is not None and frames <= last_frames:
            plan.entries.append(
                Skipped(
                    g.display,
                    f"non-monotonic {_hms(frames)} <= previous",
                )
            )
            continue
        if max_tracks and count >= max_tracks:
            plan.entries.append(Skipped(g.display, f"track limit {max_tracks}"))
            continue
        start = 0.0 if count == 0 else g.seconds
        count += 1
        plan.entries.append(CueTrack(count, g.performer, g.title, start, g.seconds, g.credited))
        last_frames = frames
    if not count and not allow_empty:
        raise PlanError("no usable timestamps in setlist")
    return plan


def _hms(frames: int) -> str:
    """``H:MM:SS`` of a frame count: the time a frame comparison actually used."""
    return format_hms(frames // FRAMES_PER_SECOND)
