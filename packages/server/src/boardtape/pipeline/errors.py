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
    never replaced.
    """

    code = "publish.changed_outside"

    def __init__(
        self, changed: Sequence[str], foreign: Sequence[str], *, performance_id: int
    ) -> None:
        parts: list[str] = []
        if changed:
            parts.append(f"changed outside Boardtape: {', '.join(changed)}")
        if foreign:
            parts.append(f"not published by Boardtape: {', '.join(foreign)}")
        if changed:
            hint = (
                "Open the performance to confirm replacing each changed file with Boardtape's "
                "version, then republish it; or move the file away first to keep it."
            )
        else:
            hint = "Move or rename that file, then retry this step."
        super().__init__(
            f"Performance {performance_id} was not published, so as not to overwrite files "
            f"{'; '.join(parts)}.",
            hint=hint,
        )
        self.changed = list(changed)
        self.foreign = list(foreign)
