# SPDX-FileCopyrightText: 2026 Andrew Egenes
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""ffprobe wrapper: duration and existing chapters, and a safe way to run ffmpeg tools."""

from __future__ import annotations

import contextlib
import json
import math
import os
import signal
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ..config.settings import ENV_PREFIX, get_settings


class ProbeError(RuntimeError):
    """ffprobe failed or returned unusable data.

    ``killed`` is true when the system stopped ffprobe (see :func:`killed_by_system`),
    most likely because it ran out of memory.
    """

    def __init__(self, message: str, *, killed: bool = False) -> None:
        super().__init__(message)
        self.killed = killed


@dataclass(frozen=True)
class Chapter:
    start: float
    end: float
    title: str


@dataclass(frozen=True)
class ProbeResult:
    duration: float
    chapters: tuple[Chapter, ...]


def printable(text: str) -> str:
    """``text`` with every non-printable character escaped as in ``repr``.

    File names and ffmpeg/ffprobe stderr (which quotes them) are attacker-chosen
    in a shared library: raw ESC, BEL or a newline in an error message could
    rewrite a terminal or forge a log line. Printable non-ASCII stays readable.
    """
    if text.isprintable():
        return text
    return "".join(ch if ch.isprintable() else repr(ch)[1:-1] for ch in text)


def ffprobe_bin() -> str:
    """The ffprobe to run: the ``tools.ffprobe`` setting."""
    return get_settings().tools.ffprobe


def ffmpeg_bin() -> str:
    """The ffmpeg to run: the ``tools.ffmpeg`` setting."""
    return get_settings().tools.ffmpeg


class ToolError(RuntimeError):
    """An ffmpeg tool could not be started or timed out; the message is one line."""


#: What turning ffprobe's JSON into numbers can raise: a missing key, a wrong
#: type (``"tags": []``), text that is not a number, an integer too big for a
#: float, or JSON nested too deeply to parse.
_JSON_ERRORS = (KeyError, ValueError, TypeError, AttributeError, OverflowError, RecursionError)


def _kill_group(proc: subprocess.Popen[str]) -> None:
    """SIGKILL ``proc``'s whole process group, then reap ``proc``.

    ``proc`` leads its own group (``start_new_session``), so this also reaches
    anything it started: a wrapper script's real encoder would otherwise keep
    running, and writing, after the timeout. ``proc`` is not reaped yet, so its
    pid (the group id) cannot have been reused.
    """
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    with contextlib.suppress(Exception):
        proc.communicate(timeout=10)  # drain the pipes and reap


def describe_exit(returncode: int) -> str:
    """``exit status 1`` or ``killed by signal 9 (SIGKILL)``."""
    if returncode >= 0:
        return f"exit status {returncode}"
    try:
        name = f" ({signal.Signals(-returncode).name})"
    except ValueError:
        name = ""
    return f"killed by signal {-returncode}{name}"


def killed_by_system(returncode: int) -> bool:
    """Whether a tool that :func:`run_tool` ran was stopped by SIGKILL from outside.

    :func:`run_tool` raises :class:`ToolError` on its own timeout, so a SIGKILL
    that reaches the caller came from someone else: on a server, almost always
    the kernel's out-of-memory killer, or a container's memory limit (#432).
    """
    return returncode == -signal.SIGKILL


def run_tool(
    cmd: Sequence[str], *, timeout: float, tool: str, context: str = ""
) -> subprocess.CompletedProcess[str]:
    """Run an ffmpeg tool in its own process group; blocking, so call it from a thread.

    On a timeout, or any exception while waiting (``KeyboardInterrupt`` too), the
    whole group is killed, so nothing it spawned outlives the call. Output is
    decoded as UTF-8 with replacement (stderr quotes file names, which need not
    be UTF-8). Raises :class:`ToolError` if the tool can't be started or times
    out; a non-zero exit is left to the caller (see :func:`failure_detail`).
    ``tool`` (``ffmpeg`` or ``ffprobe``) names the tool in errors, which say to
    set ``tools.<tool>``; ``context`` (e.g. ``" on 'x.m4a'"``) ends the timeout
    message.
    """
    shown = repr(cmd[0])
    hint = f"; set tools.{tool} ({ENV_PREFIX}TOOLS__{tool.upper()}) to the full path of {tool}"
    try:
        proc = subprocess.Popen(
            list(cmd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise ToolError(f"{shown} not found on PATH{hint}") from exc
    except PermissionError as exc:
        raise ToolError(f"{shown} is not executable{hint}") from exc
    except OSError as exc:
        raise ToolError(f"cannot run {shown}: {printable(exc.strerror or str(exc))}{hint}") from exc
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _kill_group(proc)
        raise ToolError(f"{tool} timed out after {timeout}s{context}") from exc
    except BaseException:
        _kill_group(proc)
        raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)


def failure_detail(proc: subprocess.CompletedProcess[str]) -> str:
    """``(exit status 1): <first 500 characters of stderr>``, escaped, on one line."""
    detail = printable(proc.stderr.strip()[:500])
    return f"({describe_exit(proc.returncode)})" + (f": {detail}" if detail else "")


def probe(path: Path, *, timeout: float = 60, ffprobe: str | None = None) -> ProbeResult:
    """ffprobe ``path`` (blocking: call from a worker thread, not the event loop).

    ``ffprobe`` is the program to run; the ``tools.ffprobe`` setting when None.
    """
    cmd = [
        ffprobe or ffprobe_bin(),
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-show_chapters",
        "-of",
        "json",
        f"file:{path.absolute()}",  # never parsed as an option or a protocol
    ]
    try:
        proc = run_tool(
            cmd,
            timeout=timeout,
            tool="ffprobe",
            context=f" on {path.name!r}",
        )
    except ToolError as exc:
        raise ProbeError(str(exc)) from exc
    if proc.returncode != 0:
        raise ProbeError(
            f"ffprobe failed on {path.name!r} {failure_detail(proc)}",
            killed=killed_by_system(proc.returncode),
        )
    try:
        data = json.loads(proc.stdout or "{}")
        duration = float(data["format"]["duration"])
    except _JSON_ERRORS as exc:
        raise ProbeError(f"ffprobe returned no duration for {path.name!r}") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise ProbeError(f"ffprobe returned invalid duration {duration!r} for {path.name!r}")

    # A malformed chapter is skipped, never an error: the caller then sees a
    # different chapter list and writes the chapters again. Non-finite times
    # ("nan", "inf" parse as floats) are malformed too; they cannot be compared.
    raw_chapters = data.get("chapters")
    chapters = []
    for ch in raw_chapters if isinstance(raw_chapters, list) else []:
        try:
            start, end = float(ch["start_time"]), float(ch["end_time"])
            title = str((ch.get("tags") or {}).get("title", ""))
        except _JSON_ERRORS:
            continue
        if math.isfinite(start) and math.isfinite(end):
            chapters.append(Chapter(start=start, end=end, title=title))
    return ProbeResult(duration=duration, chapters=tuple(chapters))
