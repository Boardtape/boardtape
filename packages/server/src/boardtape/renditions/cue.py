# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""CUE sidecar rendering.

The ``FILE`` basename is passed in by the caller, so a reconciliation move can
re-render the sheet for the new name without touching anything else.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from boardtape_sdk.timecode import format_cue_time, format_hms, to_frames

from .. import __version__
from ..chapters.planner import ChapterPlan, CueTrack

DEFAULT_GENRE = "DJ Set"
_REM_KEY_RE = re.compile(r"[A-Z0-9_]+")


class CueError(ValueError):
    """The sheet can't be rendered faithfully (bad FILE name or REM key)."""


@dataclass(frozen=True)
class CueHeader:
    performer: str
    title: str
    source_url: str = ""
    #: extra ``REM <KEY> <value>`` lines after SOURCE, e.g. (("YOUTUBE_ID", "..."),)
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
    CUE readers reject; the default 99-track cap avoids that."""
    lines = [
        f'REM GENRE "{cue_quote(header.genre)}"',
        f'REM COMMENT "{cue_quote(header.generator)}"',
    ]
    if header.source_url:
        lines.append(f'REM SOURCE "{cue_quote(header.source_url)}"')
    for key, value in header.remarks:
        if not _REM_KEY_RE.fullmatch(key):
            raise CueError(f"invalid REM key {key!r} (A-Z, 0-9 and _ only)")
        lines.append(f"REM {key} {cue_quote(value)}")
    lines.append(f'PERFORMER "{cue_quote(header.performer or "Unknown Artist")}"')
    lines.append(f'TITLE "{cue_quote(header.title or Path(file_name).stem)}"')
    lines.append(f'FILE "{cue_file_name(file_name)}" WAVE')

    in_track = False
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
