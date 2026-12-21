# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The errors a pipeline job stops on. Each says what happened and what to do next.

A job's error is stored as it is and shown to people in Activity, so the
message never holds a path outside the library or a value a person did not
enter or see. None of these is worth retrying on its own (``retryable`` is
false) unless it says so: the operator acts, then retries the job.
"""

from __future__ import annotations

from collections.abc import Sequence

from ..errors import BoardtapeError

__all__ = [
    "ChangedOutside",
    "ItemIsLive",
    "NotEnoughLibrarySpace",
    "PerformanceGone",
    "PipelineInputMissing",
    "PlanInvalid",
    "RenderFailed",
    "SourceInstanceMissing",
    "TracklistImporterMissing",
    "TracklistTargetMissing",
    "UnreadableAudio",
    "UnsafeMediaPath",
    "WorkingCopyMissing",
]


class PerformanceGone(BoardtapeError):
    """The performance, its recording or its library no longer exists."""

    code = "pipeline.performance_gone"


class SourceInstanceMissing(BoardtapeError):
    """The source instance that the recording came from was deleted."""

    code = "pipeline.source_instance_missing"


class UnsafeMediaPath(BoardtapeError):
    """A source plugin returned a file outside the job's work directory, or not a regular file.

    SEC-8: nothing a plugin returns may make the core read outside the work directory.
    """

    code = "pipeline.unsafe_media_path"


class WorkingCopyMissing(BoardtapeError):
    """The recording's downloaded audio is gone, or is not what was downloaded (REC-6, PUB-11)."""

    code = "pipeline.working_copy_missing"


class NotEnoughLibrarySpace(BoardtapeError):
    """The library's disk has too little free space for what the download will publish (PERF-6)."""

    code = "pipeline.not_enough_space"


class UnreadableAudio(BoardtapeError):
    """ffprobe could not read the downloaded file as audio."""

    code = "pipeline.unreadable_audio"


class PlanInvalid(BoardtapeError):
    """The active tracklist cannot be turned into chapters for this recording."""

    code = "pipeline.plan_invalid"


class RenderFailed(BoardtapeError):
    """Tags or chapters could not be written into the copy to publish."""

    code = "pipeline.render_failed"


class PipelineInputMissing(BoardtapeError):
    """A step's input, which the step before it made, is gone or has changed."""

    code = "pipeline.input_missing"


class ItemIsLive(BoardtapeError):
    """The item is a live stream or an upcoming premiere: it is never queued (ING-5)."""

    code = "ingest.live_or_upcoming"


class TracklistTargetMissing(BoardtapeError):
    """A tracklist names no recording, or one that matches nothing, and none was chosen (ING-9)."""

    code = "tracklist.no_performance"


class TracklistImporterMissing(BoardtapeError):
    """No setlist importer can read what was handed in, or the one named cannot run."""

    code = "tracklist.no_importer"


class ChangedOutside(BoardtapeError):
    """A publish would replace a file Boardtape did not write there (REC-3, REC-4).

    ``changed`` are this performance's own files, changed outside Boardtape:
    the operator may confirm replacing each. ``foreign`` are files Boardtape
    never published, at a path the performance is now published to: they are
    never replaced. Each is a ``(rendition, key)`` pair, so the message names
    which file it is and where it is in the library; that message, and the
    hint saying what to do, are what Activity shows for the failed job.
    """

    code = "publish.changed_outside"

    def __init__(
        self,
        changed: Sequence[tuple[str, str]],
        foreign: Sequence[tuple[str, str]],
        *,
        performance_id: int,
    ) -> None:
        def named(files: Sequence[tuple[str, str]]) -> str:
            return "; ".join(f"the {_FILE_NAMES.get(r, r)} at {key!r}" for r, key in files)

        parts: list[str] = []
        if changed:
            parts.append(f"changed outside Boardtape: {named(changed)}")
        if foreign:
            parts.append(f"not published by Boardtape: {named(foreign)}")
        hints: list[str] = []
        if foreign:
            hints.append(
                f"Move {_them(foreign)} out of the library, or rename "
                f"{'it' if len(foreign) == 1 else 'them'}, then retry this job."
            )
        if changed:
            hints.append(
                f"To keep {_them(changed)}, move {'it' if len(changed) == 1 else 'them'} out "
                "of the library, then retry this job; to replace "
                f"{'it' if len(changed) == 1 else 'them'} with Boardtape's version, confirm "
                "on the performance's page and republish."
            )
        super().__init__(
            f"Performance {performance_id} was not published, so as not to overwrite files "
            f"{'; and '.join(parts)}.",
            hint=" ".join(hints),
        )
        self.changed = [key for _, key in changed]
        self.foreign = [key for _, key in foreign]


# How a failed publish names each rendition (PUB-1).
_FILE_NAMES = {"audio": "audio file", "cover": "cover", "cue": "CUE sheet"}


def _them(files: Sequence[tuple[str, str]]) -> str:
    keys = [repr(key) for _, key in files]
    return keys[0] if len(keys) == 1 else ", ".join(keys[:-1]) + " and " + keys[-1]
