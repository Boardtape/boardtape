# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""CUE sidecar rendering.

The ``FILE`` basename is passed in by the caller, so a reconciliation move can
re-render the sheet for the new name without touching anything else.

The header names the source item neutrally, as the tags do (ADR-0010, PUB-4):
``REM SOURCE`` is the source plugin's id and ``REM SOURCE_ID`` the item's id
there. ``REM TRACKLIST_URL`` is the page the tracklist came from, when it came
from one.

A plan with no tracks is one track for the whole recording, marked with a
``REM WHOLE_RECORDING`` line (:data:`WHOLE_RECORDING`) so that the manual
provider reads its ``REM SKIPPED`` lines back as the tracklist's rows. The mark
is a ``REM`` line with no value: players treat ``REM`` as a comment, and one
that shows ``REM`` keys as tags has no value to show.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .. import __version__
from ..chapters.planner import ChapterPlan, CueTrack
from ..chapters.timecode import format_cue_time, format_hms, to_frames
from . import DEFAULT_GENRE

_REM_KEY_RE = re.compile(r"[A-Z0-9_]+")

#: The ``REM`` key that marks the one track of a plan with no tracks (SET-8).
WHOLE_RECORDING = "WHOLE_RECORDING"


class CueError(ValueError):
    """The sheet can't be rendered faithfully (bad FILE name or REM key)."""


@dataclass(frozen=True)
class CueHeader:
    performer: str
    title: str
    #: The source plugin's id, such as ``youtube``, and the item's id there.
    source: str = ""
    source_id: str = ""
    #: The page the tracklist came from.
    tracklist_url: str = ""
    #: extra ``REM <KEY> <value>`` lines after TRACKLIST_URL
    remarks: Sequence[tuple[str, str]] = ()
    genre: str = DEFAULT_GENRE
    generator: str = f"boardtape {__version__}"


def cue_quote(value: str) -> str:
    """CUE has no escape character: replace double quotes, drop controls, keep one line."""
    text = "".join(" " if unicodedata.category(ch) in ("Cc", "Cs") else ch for ch in value)
    return " ".join(text.replace('"', "'").split())


def cue_file_name(file_name: str) -> str:
    """``file_name`` exactly as given, or :class:`CueError` if CUE can't express it.

    Unlike titles, the FILE value must not be rewritten: a changed name would
    point at a file that doesn't exist. The publisher's file-name rules must keep
    names within what this accepts.
    """
    if not file_name or cue_quote(file_name) != file_name or "/" in file_name:
        raise CueError(f"file name not representable in a CUE sheet: {file_name!r}")
    return file_name


def render_cue(plan: ChapterPlan, header: CueHeader, file_name: str) -> str:
    """Render the sheet. ``max_tracks=0`` plans can yield ``TRACK 100+``, which many
    CUE readers reject; the default 99-track cap avoids that.

    A plan with no tracks (a tracklist with no usable timings, SET-8) is one
    track, the whole recording under the header's performer and title, with
    every row a ``REM SKIPPED`` line and its reason. A ``REM WHOLE_RECORDING``
    line marks that track, so that the sheet reads back as its rows (ING-14)."""
    lines = [
        f'REM GENRE "{cue_quote(header.genre)}"',
        f'REM COMMENT "{cue_quote(header.generator)}"',
    ]
    for key, value in (
        ("SOURCE", header.source),
        ("SOURCE_ID", header.source_id),
        ("TRACKLIST_URL", header.tracklist_url),
    ):
        if value:
            lines.append(f'REM {key} "{cue_quote(value)}"')
    for key, value in header.remarks:
        if not _REM_KEY_RE.fullmatch(key):
            raise CueError(f"invalid REM key {key!r} (A-Z, 0-9 and _ only)")
        lines.append(f"REM {key} {cue_quote(value)}")
    lines.append(f'PERFORMER "{cue_quote(header.performer or "Unknown Artist")}"')
    lines.append(f'TITLE "{cue_quote(header.title or Path(file_name).stem)}"')
    lines.append(f'FILE "{cue_file_name(file_name)}" WAVE')

    in_track = False
    if not plan.tracks:
        # SET-8: no row gives a chapter. A FILE needs a TRACK, so the whole
        # recording is the one track, and every row is skipped within it. The
        # mark says the track is not a row, so the sheet reads back as its rows.
        lines.append("  TRACK 01 AUDIO")
        lines.append(f'    PERFORMER "{cue_quote(header.performer or "Unknown Artist")}"')
        lines.append(f'    TITLE "{cue_quote(header.title or Path(file_name).stem)}"')
        lines.append(f"    REM {WHOLE_RECORDING}")
        lines.append(f"    INDEX 01 {format_cue_time(0)}")
        in_track = True
    for entry in plan.entries:
        if isinstance(entry, CueTrack):
            in_track = True
            lines.append(f"  TRACK {entry.number:02d} AUDIO")
            lines.append(f'    PERFORMER "{cue_quote(entry.performer)}"')
            lines.append(f'    TITLE "{cue_quote(entry.title)}"')
            if to_frames(entry.original) != to_frames(entry.start):
                lines.append(f"    REM ORIGINAL_START {format_hms(entry.original)}")
            lines.append(f"    INDEX 01 {format_cue_time(entry.start)}")
        else:
            indent = "    " if in_track else "  "
            lines.append(
                f'{indent}REM SKIPPED "{cue_quote(entry.display)}" ({cue_quote(entry.reason)})'
            )
    return "\n".join(lines) + "\n"
