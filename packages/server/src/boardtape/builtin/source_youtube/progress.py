# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Parser for the stdout of a yt-dlp download job (ADR-0005, progress spike).

``download_argv`` makes yt-dlp print three kinds of lines on stdout, the first
two behind the job's own ``StdoutMarkers`` (a random token, shown here as
``<token>``):

- ``[boardtape:progress:<token>] {json}``: one per download progress hook call,
  from ``--progress-template``;
- ``[boardtape:file:<token>] /path``: the finished file, from
  ``--print after_move:``;
- yt-dlp's normal log, ``[component] message``, kept by ``--no-quiet``.

A job feeds stdout to a :class:`LineReader`, which splits it on ``\n``, ``\r``
and ``\r\n`` (``--wait-for-video`` redraws its countdown with ``\r`` only, for
as long as the wait lasts) and bounds each line to ``MAX_LINE``. ``parse_line``
turns each line into a :class:`Progress`, a :class:`FileDone` or a
:class:`LogLine`, and never raises: a malformed marker line becomes a log line.

The log carries text from outside: the job's URL, a skipped live stream's title
(line breaks included), playlist titles if ``extra_args`` allows a playlist.
That is why the markers carry a token, and why a log line's stage is advisory
and its text must be shown escaped. A :class:`FileDone` still names a path the
job must check: the expected file in the job's workdir, and a regular file. A
job given a playlist (``extra_args`` ``--yes-playlist``) can see several. Only
stdout is parsed. yt-dlp writes warnings, errors and ``--verbose`` output to
stderr, which the job keeps as log text.

Stage mapping (``LogLine.stage``), from the log line's ``[component]``:

==================  =========================================================
``resolving``       extractors (``[youtube]``, ``[youtube:tab]``, ...) and ``[info]``
``waiting``         ``[download] Sleeping ...`` (``--sleep-interval``) and
                    ``[wait]`` (``--wait-for-video``)
``downloading``     ``[download]`` otherwise, and the other downloaders
                    (``[hlsnative]``, ``[dashsegments]``, ``[ffmpeg]``,
                    ``[youtube_live_chat]``)
``post-processing`` the post-processors that run on the downloaded file
                    (``[ExtractAudio]``, ``[FixupM4a]``, ``[Metadata]``, ...)
``None``            anything else, including ``[ThumbnailsConvertor]`` and
                    ``[MoveFiles]``: the thumbnail is converted before the
                    download starts, and the files are moved after the
                    post-processors, so neither marks a stage of its own
==================  =========================================================

Only the download reports a fraction, and it is per download: a job that
downloads more than one file (an ``extra_args`` format such as ``a+b``) starts
again from 0. When yt-dlp downloads formats in parallel (``--live-from-start``
with a ``bv+ba`` format) it prefixes each progress line with ``1:`` or ``2:``;
those lines aren't parsed, and the job shows no fraction. Post-processing has
none, so a job shows it as an indeterminate step until the file line.

Recorded output from yt-dlp 2026.11.23 is in
``packages/server/tests/fixtures/ytdlp/``.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from enum import StrEnum

from .argv import StdoutMarkers

#: Longer lines are kept as (truncated) log text and never parsed as markers.
MAX_LINE = 64 * 1024
#: Largest byte count kept (SQLite's INTEGER); anything above is unknown.
_MAX_INT = 2**63 - 1
_BREAK = re.compile(r"\r\n?|\n")

_COMPONENT = re.compile(r"\[([A-Za-z][A-Za-z0-9_:-]*)\] ")

#: Post-processors that run on the downloaded media, by their ``pp_key()``
#: (tests check each against the installed yt-dlp).
_POST_PROCESSORS = frozenset(
    {
        "ExtractAudio",
        "Merger",
        "Metadata",
        "EmbedThumbnail",
        "EmbedSubtitle",
        "SubtitlesConvertor",
        "VideoConvertor",
        "VideoRemuxer",
        "ModifyChapters",
        "SplitChapters",
        "SponsorBlock",
        "XAttrMetadata",
        "Concat",
    }
)
#: ``[download]`` and the downloaders' ``FD_NAME``s.
_DOWNLOADERS = frozenset({"download", "hlsnative", "dashsegments", "ffmpeg", "youtube_live_chat"})
#: yt-dlp's progress hook statuses. ``error`` is never formatted with
#: ``--progress-template``, so it can't reach stdout.
_STATUSES = frozenset({"downloading", "finished"})


class Stage(StrEnum):
    RESOLVING = "resolving"
    WAITING = "waiting"
    DOWNLOADING = "downloading"
    POST_PROCESSING = "post-processing"


@dataclass(frozen=True)
class Progress:
    """One progress line: a call of yt-dlp's progress hook."""

    #: ``downloading`` or ``finished``.
    status: str
    downloaded_bytes: int | None = None
    #: ``total_bytes``, else ``total_bytes_estimate`` (fragmented downloads).
    total_bytes: int | None = None
    total_is_estimate: bool = False
    fragment_index: int | None = None
    fragment_count: int | None = None
    #: Bytes per second.
    speed: float | None = None
    #: Seconds.
    eta: float | None = None

    @property
    def fraction(self) -> float | None:
        """Share of the download done, 0.0 to 1.0, or None if unknown.

        Fragment counters come before byte counts for fragmented downloads:
        ``total_bytes_estimate`` is extrapolated from the first fragments and
        jumps around at the start (1 KiB, then 123 KiB, then about 10 MB in the
        recorded HLS download), while the fragment count is fixed.
        """
        if self.status == "finished":
            return 1.0
        if self.fragment_count and self.fragment_index is not None:
            return _clamp(self.fragment_index / self.fragment_count)
        if self.total_bytes and self.downloaded_bytes is not None:
            return _clamp(self.downloaded_bytes / self.total_bytes)
        return None


@dataclass(frozen=True)
class FileDone:
    """The file line: the finished file, after all post-processing.

    An absolute path, as yt-dlp printed it. The job must still check that it is
    the file it expects in its workdir before using it.
    """

    path: str


@dataclass(frozen=True)
class LogLine:
    text: str
    #: The ``[component]`` without brackets, or None.
    component: str | None = None
    stage: Stage | None = None


Event = Progress | FileDone | LogLine


class LineReader:
    """Splits yt-dlp's stdout into lines as it arrives, in bounded memory.

    ``feed`` takes decoded chunks of any size and returns the complete lines;
    ``close`` returns what is left. A line ends at ``\n``, ``\r`` or ``\r\n``,
    even across chunks. Of a line longer than ``MAX_LINE`` only the first
    ``MAX_LINE + 1`` characters are kept (``parse_line`` then truncates it).
    """

    def __init__(self) -> None:
        self._buffer = ""
        self._overflow = False  # the current line passed the limit
        self._after_cr = False  # the last chunk ended in "\r"

    def feed(self, chunk: str) -> list[str]:
        if not chunk:  # an EOF read or a decoder with nothing to give yet
            return []
        if self._after_cr and chunk.startswith("\n"):
            chunk = chunk[1:]  # the "\n" of a "\r\n" split across chunks
        self._after_cr = chunk.endswith("\r")
        lines: list[str] = []
        start = 0
        for match in _BREAK.finditer(chunk):
            lines.append(self._take(chunk[start : match.start()]))
            self._buffer, self._overflow = "", False
            start = match.end()
        self._take(chunk[start:], keep=True)
        return lines

    def close(self) -> list[str]:
        rest = [self._take("")] if self._buffer or self._overflow else []
        self._buffer, self._overflow, self._after_cr = "", False, False
        return rest

    def _take(self, piece: str, *, keep: bool = False) -> str:
        """Add ``piece`` to the current line, within the limit; return the line."""
        if not self._overflow:
            self._buffer += piece[: MAX_LINE + 1 - len(self._buffer)]
            self._overflow = len(self._buffer) > MAX_LINE
        return "" if keep else self._buffer


def parse_line(line: str, markers: StdoutMarkers) -> Event:
    """Parse one line of yt-dlp's stdout (with or without its line ending).

    ``markers`` must be the ones the job's arguments were built with.
    """
    line = line.rstrip("\r\n")
    if len(line) > MAX_LINE:
        return LogLine(line[:MAX_LINE])
    if line.startswith(markers.progress):
        progress = _progress(line[len(markers.progress) :])
        if progress is not None:
            return progress
        return LogLine(line)
    if line.startswith(markers.file):
        path = line[len(markers.file) :]
        if path.startswith("/"):  # yt-dlp prints an absolute filepath; "NA" if missing
            return FileDone(path)
        return LogLine(line)
    match = _COMPONENT.match(line)
    if match is None or match.group(1).startswith("boardtape"):
        # A marker without this job's token is text from somewhere else.
        return LogLine(line)
    component = match.group(1)
    return LogLine(line, component, _stage(component, line[match.end() :]))


def _stage(component: str, message: str) -> Stage | None:
    if component == "wait" or (component == "download" and message.startswith("Sleeping ")):
        return Stage.WAITING
    if component in _DOWNLOADERS:
        return Stage.DOWNLOADING
    if component in _POST_PROCESSORS or component.startswith("Fixup"):
        return Stage.POST_PROCESSING
    if component[0].islower() and component != "debug":
        # "info" and the YouTube extractors a job's watch URL resolves with
        # ("youtube", "youtube:tab") are lower case; post-processors and the
        # MoveFiles step are CamelCase. ("debug" goes to stderr; kept out in
        # case a runner ever merges the streams.)
        return Stage.RESOLVING
    return None


def _progress(payload: str) -> Progress | None:
    try:
        data = json.loads(payload)
    except (ValueError, RecursionError):  # RecursionError: deeply nested JSON
        return None
    if not isinstance(data, dict):
        return None
    status = data.get("status")
    if not isinstance(status, str) or status not in _STATUSES:  # a list is unhashable
        return None
    total = _int(data.get("total_bytes")) or None  # 0 is no total
    estimate = total is None
    if estimate:
        total = _int(data.get("total_bytes_estimate")) or None
    return Progress(
        status=status,
        downloaded_bytes=_int(data.get("downloaded_bytes")),
        total_bytes=total,
        total_is_estimate=estimate and total is not None,
        fragment_index=_int(data.get("fragment_index")),
        fragment_count=_int(data.get("fragment_count")),
        speed=_float(data.get("speed")),
        eta=_float(data.get("eta")),
    )


def _float(value: object) -> float | None:
    """A finite, non-negative number, else None (yt-dlp sends null while unknown)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:  # an int too large for a float
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value if 0 <= value <= _MAX_INT else None  # exact: no float on the way
    number = _float(value)
    # total_bytes_estimate is a float ("9963269.42857143").
    if number is None or number > _MAX_INT:
        return None
    return int(number)


def _clamp(value: float) -> float:
    return min(1.0, max(0.0, value))
