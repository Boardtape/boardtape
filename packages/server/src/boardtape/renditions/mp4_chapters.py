# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Native MP4 chapters via ffmpeg ffmetadata.

Music Assistant (and most players) understand embedded MP4 chapters even when
they ignore external ``.cue`` sidecars, so the same validated track groups are
written as chapters into the ``.m4a``.

Flow: render ffmetadata -> ``ffmpeg -map 0:a -map_metadata 0 -map_chapters 1
-codec copy`` into a hidden temp file next to the original -> restore every
original MP4 tag (incl. cover art, which ``-map 0:a`` drops) with mutagen ->
sanity-check duration/chapter count with ffprobe -> fsync -> ``os.replace``.
Every failure is a :class:`ChapterError` and leaves the original untouched.

:func:`remove_chapters` takes a file's chapters away the same way, with
``-map_chapters -1`` and no ffmetadata, and does nothing to a file that has
none. The render uses it when the plan has no chapters, so chapters the
working copy carries never reach a publication (PUB-1).

Titles go through :func:`chapter_title` both when writing and when comparing,
so what ffmpeg stores (one line, at most 255 UTF-8 bytes in the Nero ``chpl``
atom) is exactly what the next run expects, and an unchanged file is never
remuxed again.

ffmpeg runs in its own process group, killed whole on a timeout (see
:func:`boardtape.media.probe.run_tool`). The call blocks: run it from a worker
thread (``asyncio.to_thread``), never on the event loop.

The step's memory grows with the recording's length, not its size (#432):
ffmpeg's MP4 demuxer and muxer each keep an entry for every AAC frame until
the file is written. :func:`memory_needed` is the measured line. When the
system stops ffmpeg or ffprobe, most likely for want of memory, the error is a
:class:`ChapterOutOfMemory` that says how much a recording this long needs.
"""

from __future__ import annotations

import contextlib
import math
import os
import tempfile
import unicodedata
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

from mutagen.mp4 import MP4

from ..media.probe import (
    Chapter,
    ProbeError,
    ToolError,
    failure_detail,
    ffmpeg_bin,
    killed_by_system,
    printable,
    probe,
    run_tool,
)
from ..storage.atomic import make_tmp_sibling
from ._replace import replace_durably


class ChapterError(RuntimeError):
    """Chapter injection failed; the original file is untouched."""


class ChapterOutOfMemory(ChapterError):
    """The system stopped ffmpeg or ffprobe, most likely because it ran out of memory.

    ``needed`` is :func:`memory_needed` for the recording, in bytes, when its
    length and sample rate could be read.
    """

    def __init__(self, message: str, *, needed: int | None) -> None:
        super().__init__(message)
        self.needed = needed


#: The chapter step's peak memory, measured for #432 with the image's ffmpeg
#: (9.1, linux/arm64): about 16 to 18 MiB, plus 131 to 152 bytes for every AAC
#: frame, most of it the MP4 demuxer's and muxer's index entries. ffprobe, which
#: checks the result, needs less. Rounded up; docs.boardtape.org quotes it.
#: Another build's start can be higher (Ubuntu 24.04's ffmpeg 6.1: 58 to 71
#: MiB), with about 105 bytes a frame.
MEMORY_BASE: Final = 20 * 1024 * 1024
MEMORY_PER_FRAME: Final = 150
#: Samples in one AAC frame (one channel).
AAC_FRAME_SAMPLES: Final = 1024


def memory_needed(duration: float, sample_rate: int) -> int:
    """About the most memory, in bytes, the chapter step's ffmpeg needs for an AAC recording."""
    frames = math.ceil(max(duration, 0.0) * max(sample_rate, 0) / AAC_FRAME_SAMPLES)
    return MEMORY_BASE + MEMORY_PER_FRAME * frames


def _needed(mp4: MP4) -> int | None:
    info = getattr(mp4, "info", None)
    length = getattr(info, "length", 0) or 0
    rate = getattr(info, "sample_rate", 0) or 0
    if not (isinstance(length, int | float) and isinstance(rate, int)):
        return None
    if not (math.isfinite(length) and length > 0 and rate > 0):
        return None
    return memory_needed(length, rate)


def _out_of_memory(what: str, needed: int | None) -> ChapterOutOfMemory:
    note = "; the system most likely stopped it because it ran out of memory"
    if needed is not None:
        note += f": a recording this long needs about {math.ceil(needed / 2**20)} MiB for this step"
    return ChapterOutOfMemory(what + note, needed=needed)


#: The Nero ``chpl`` atom stores at most 255 bytes per title; ffmpeg cuts there,
#: possibly inside a UTF-8 sequence, which mutagen then refuses to read.
MAX_TITLE_BYTES = 255


def chapter_title(value: str) -> str:
    """The title as it will be stored: one line, no controls, at most 255 UTF-8 bytes."""
    text = "".join(" " if unicodedata.category(ch) in ("Cc", "Cs") else ch for ch in value)
    text = " ".join(text.split())
    data = text.encode("utf-8")
    if len(data) > MAX_TITLE_BYTES:
        text = data[:MAX_TITLE_BYTES].decode("utf-8", errors="ignore").rstrip()
    # A trailing backslash would escape the line break in ffmetadata; strip
    # backslashes and spaces together ("a \\ \\" must not end in one either).
    return text.rstrip("\\ ")


def escape_ffmeta(value: str) -> str:
    out = value.replace("\\", "\\\\")
    for ch in "=;#":
        out = out.replace(ch, "\\" + ch)
    return out.replace("\n", "\\\n")


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


def render_ffmetadata(chapters: Sequence[Chapter]) -> str:
    """The ffmetadata document; ValueError for a non-finite, negative or reversed chapter."""
    lines = [";FFMETADATA1"]
    for ch in chapters:
        if not (math.isfinite(ch.start) and math.isfinite(ch.end) and 0 <= ch.start <= ch.end):
            raise ValueError(f"invalid chapter times {ch.start!r}..{ch.end!r} ({ch.title!r})")
        lines += [
            "[CHAPTER]",
            "TIMEBASE=1/1000",
            f"START={_ms(ch.start)}",
            f"END={_ms(ch.end)}",
            f"title={escape_ffmeta(chapter_title(ch.title))}",
        ]
    return "\n".join(lines) + "\n"


def chapters_match(existing: Sequence[Chapter], wanted: Sequence[Chapter], tol_ms: int = 2) -> bool:
    if len(existing) != len(wanted):
        return False
    return all(
        abs(_ms(a.start) - _ms(b.start)) <= tol_ms and a.title == chapter_title(b.title)
        for a, b in zip(existing, wanted, strict=True)
    )


def write_chapters(
    audio: Path,
    chapters: Sequence[Chapter],
    *,
    existing: Sequence[Chapter] = (),
    expected_duration: float | None = None,
    timeout: float = 900,
    ffmpeg: str | None = None,
    ffprobe: str | None = None,
) -> bool:
    """Embed ``chapters`` into ``audio``. Returns False if they were already there.

    ``ffmpeg`` and ``ffprobe`` are the programs to run; the ``tools`` settings when None.
    """
    if not chapters:
        raise ChapterError("no chapters to write")
    if existing and chapters_match(existing, chapters):
        return False

    try:
        mp4 = MP4(audio)
        original_tags = dict(mp4.tags or {})
    except Exception as exc:  # mutagen raises a variety of errors on bad files
        raise ChapterError(
            f"cannot read MP4 tags from {audio.name!r}: {printable(str(exc))}"
        ) from exc
    needed = _needed(mp4)

    try:
        metadata = render_ffmetadata(chapters)
    except (TypeError, ValueError) as exc:  # e.g. Chapter(nan, ...)
        raise ChapterError(f"invalid chapters: {exc}") from exc

    # Both temp files are created inside the try, so nothing leaks, whatever
    # fails (including a KeyboardInterrupt).
    out: Path | None = None
    meta_path: Path | None = None
    try:
        try:
            out = make_tmp_sibling(audio)
            fd, meta_name = tempfile.mkstemp(suffix=".ffmeta")
            meta_path = Path(meta_name)
            with os.fdopen(fd, "w", encoding="utf-8") as meta_fh:
                meta_fh.write(metadata)
        except OSError as exc:  # e.g. a read-only directory, ENOSPC
            raise ChapterError(f"cannot create temp files: {_os_detail(exc)}") from exc
        replaced = _remux(
            audio,
            out,
            meta_path,
            chapters,
            original_tags,
            expected_duration,
            timeout,
            (ffmpeg or ffmpeg_bin(), ffprobe),
            needed,
        )
    finally:
        for leftover in (out, meta_path):
            if leftover is not None:
                with contextlib.suppress(FileNotFoundError):
                    leftover.unlink()
    return replaced


def remove_chapters(
    audio: Path,
    *,
    expected_duration: float | None = None,
    timeout: float = 900,
    ffmpeg: str | None = None,
    ffprobe: str | None = None,
) -> bool:
    """Take every chapter out of ``audio``. Returns False if it had none.

    ``ffmpeg`` and ``ffprobe`` are the programs to run; the ``tools`` settings when None.
    """
    try:
        found = probe(audio, ffprobe=ffprobe)
    except ProbeError as exc:
        if exc.killed:
            raise _out_of_memory(f"cannot read {audio.name!r}: {exc}", None) from exc
        raise ChapterError(f"cannot read {audio.name!r}: {exc}") from exc
    if not found.chapters:
        return False
    try:
        mp4 = MP4(audio)
        original_tags = dict(mp4.tags or {})
    except Exception as exc:  # mutagen raises a variety of errors on bad files
        raise ChapterError(
            f"cannot read MP4 tags from {audio.name!r}: {printable(str(exc))}"
        ) from exc
    needed = _needed(mp4)
    out: Path | None = None
    try:
        try:
            out = make_tmp_sibling(audio)
        except OSError as exc:
            raise ChapterError(f"cannot create a temp file: {_os_detail(exc)}") from exc
        return _remux(
            audio,
            out,
            None,
            (),
            original_tags,
            expected_duration,
            timeout,
            (ffmpeg or ffmpeg_bin(), ffprobe),
            needed,
        )
    finally:
        if out is not None:
            with contextlib.suppress(FileNotFoundError):
                out.unlink()


def _remux(
    audio: Path,
    out: Path,
    meta_path: Path | None,
    chapters: Sequence[Chapter],
    original_tags: dict[str, Any],
    expected_duration: float | None,
    timeout: float,
    tools: tuple[str, str | None],
    needed: int | None,
) -> bool:
    """ffmpeg ``audio`` + ``meta_path`` into ``out``, verify, then replace ``audio``.

    With no ``meta_path``, ``out`` has no chapters at all. ``needed`` is
    :func:`memory_needed` for ``audio``, for the error if the system stops a tool.
    """
    ffmpeg, ffprobe = tools
    inputs = ["-i", f"file:{audio.absolute()}"]  # never an option or a protocol, whatever the name
    if meta_path is not None:
        inputs += ["-i", f"file:{meta_path.absolute()}"]
    cmd = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *inputs,
        "-map",
        "0:a",
        "-map_metadata",
        "0",
        "-map_chapters",
        "1" if meta_path is not None else "-1",
        "-codec",
        "copy",
        "-f",
        "ipod",
        f"file:{out.absolute()}",
    ]
    try:
        proc = run_tool(cmd, timeout=timeout, tool="ffmpeg")
    except ToolError as exc:
        raise ChapterError(str(exc)) from exc
    if proc.returncode != 0:
        if killed_by_system(proc.returncode):
            raise _out_of_memory(f"ffmpeg failed {failure_detail(proc)}", needed)
        raise ChapterError(f"ffmpeg failed {failure_detail(proc)}")

    try:
        muxed = MP4(out)
        if muxed.tags is None:
            muxed.add_tags()
        tags = muxed.tags
        assert tags is not None
        tags.clear()
        for key, value in original_tags.items():
            tags[key] = value
        muxed.save()
    except Exception as exc:
        raise ChapterError(f"cannot restore tags on remuxed file: {printable(str(exc))}") from exc

    try:
        check = probe(out, ffprobe=ffprobe)
    except ProbeError as exc:
        if exc.killed:
            raise _out_of_memory(f"remuxed file failed verification: {exc}", needed) from exc
        raise ChapterError(f"remuxed file failed verification: {exc}") from exc
    if len(check.chapters) != len(chapters):
        raise ChapterError(
            f"remuxed file has {len(check.chapters)} chapters, expected {len(chapters)}"
        )
    if expected_duration is not None and abs(check.duration - expected_duration) > 1.0:
        raise ChapterError(
            f"remuxed duration {check.duration:.2f}s differs from {expected_duration:.2f}s"
        )

    try:
        replace_durably(out, audio)
    except OSError as exc:
        raise ChapterError(f"cannot replace {audio.name!r}: {_os_detail(exc)}") from exc
    return True


def _os_detail(exc: OSError) -> str:
    return printable(exc.strerror or str(exc))
