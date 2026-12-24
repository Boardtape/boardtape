# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Runs the yt-dlp executable for one job: the four rules of ADR-0005.

A run is one ``yt-dlp`` subprocess, started by :class:`YtDlpRun` with the
arguments from ``argv.py``:

- **Its own session and process group,** with ``stdin`` closed, ``cwd`` set to
  the run's directory and the minimal environment of ``subprocess_env``: no
  ``BOARDTAPE*`` variable, no proxy variable, ``HOME`` and the XDG directories
  inside the run's directory.
- **Rule 1, stopping.** Leaving the ``async with`` block while yt-dlp still
  runs (the job was cancelled, a listing was stopped early, an error was
  raised) signals the whole group: ``SIGTERM``, then ``SIGKILL`` after
  ``grace`` seconds. A run that ended by itself still waits for the rest of its
  group (ffmpeg may still be writing) and stops it the same way. The block is
  left only once no process of the group is left, so the caller may then touch
  the directory. If the group survives ``SIGKILL`` (it should not),
  :class:`ProcessGroupStuck` is raised and the directory must be left alone.
  A child that outlives yt-dlp is reaped by the init process (``tini`` in the
  image); without one, its zombie would count as still running.
- **Rule 2, the finished file.** The runner only reports what yt-dlp printed;
  ``FileDone`` events carry the job's own token (``StdoutMarkers``). The caller
  checks the path against the one file it expects.
- **Rule 3, starting again** belongs to the caller: it deletes the directory of
  a run that was cancelled or failed before the file line.
- **Rule 4, progress.** Every parsed progress line goes to ``ctx.progress``;
  the core keeps the latest values and writes them at its own pace. A stage
  is reported when it changes.

**Logging and redaction.** yt-dlp's log on stdout (``--no-quiet``) and
everything on stderr go to ``ctx.log``, the job log, one record per line,
through :func:`redact`: a ``pot=`` value (the PO token in a media URL, which
the ffmpeg downloader can log even without ``--verbose``), the value of a
``Cookie``, ``Set-Cookie`` or ``Authorization`` header, and the run's own
``secrets`` (the instance's cookie values and proxy password, which yt-dlp's
debug log shows in its proxy map) never reach it. Only
``ERROR:`` lines on stderr are kept for the error the job reports, and they
are redacted too. stderr's ``WARNING:`` lines are logged as warnings, never
turned into user-facing job warnings: yt-dlp prints harmless ones on every run.

:class:`RunLimiter` keeps one plugin instance's runs within its
``RateLimitPolicy`` (SRC-7): at most ``max_concurrent_downloads`` downloads at
a time, and run starts spaced by ``min_interval_ms`` and
``requests_per_minute``, where one run of yt-dlp is one request.

:func:`check_free_space` is the disk-space check of PERF-6 on the directory a
download writes to.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import math
import os
import re
import shutil
import signal
import sys
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Self

from pydantic import SecretStr

from boardtape_sdk import JobContext, PluginError, RateLimitedError, RateLimitPolicy

from .argv import StdoutMarkers, subprocess_env
from .override import effective
from .progress import Event, LineReader, LogLine, Progress, Stage, parse_line

#: Seconds between SIGTERM and SIGKILL (ADR-0005: yt-dlp dies from SIGTERM at once).
GRACE_SECONDS = 10.0
#: Seconds to wait for the group to disappear after SIGKILL.
KILL_WAIT_SECONDS = 5.0
#: How often the group is polled while it is being waited for.
_POLL_SECONDS = 0.05
#: stdout is read in chunks of this size.
_CHUNK = 64 * 1024
#: The stream buffer limit, ``create_subprocess_exec``'s default.
_STREAM_LIMIT = 64 * 1024
#: ``ERROR:`` lines kept for the job's error, the last ones.
_ERRORS_KEPT = 5
#: Longest message an error carries.
_MESSAGE_LIMIT = 500

REDACTED = "<redacted>"
#: ``pot=<token>`` in a query, ``/pot/<token>`` in a path-style media URL.
_POT = re.compile(r"(?i)(?<![a-z0-9_])(pot)([=/])[^\s&/\"'<>,;]+")
_SECRET_HEADER = re.compile(
    r"(?i)(?<![a-z0-9_-])((?:set-)?cookie|(?:proxy-)?authorization)(\"?\s*[:=]\s*\"?)[^\r\n]*"
)


def redact(line: str, secrets: Iterable[str] = ()) -> str:
    """``line`` without ``secrets``, PO tokens, and cookie or authorization header values."""
    for secret in sorted(secrets, key=len, reverse=True):  # one may contain another
        line = line.replace(secret, REDACTED)
    line = _POT.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", line)
    return _SECRET_HEADER.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", line)


def find_ytdlp(base_path: str | None = None) -> Path | None:
    """The ``yt-dlp`` to run: an update's, the one installed beside the server, or one on ``PATH``.

    First the one *Update yt-dlp now* installed, while it passed its self-test
    and is newer than the bundled one (SRC-8, ``override.effective``). Else the
    one beside ``sys.executable``, the bundled version (the image's virtual
    environment). Else ``PATH``, searched as the subprocess will see it:
    absolute entries only.
    """
    if (installed := effective()) is not None:
        return installed.executable
    beside = Path(sys.executable).parent / "yt-dlp"
    if beside.is_file() and os.access(beside, os.X_OK):
        return beside
    path = subprocess_env(Path("/"), {"PATH": base_path or os.environ.get("PATH", "")})["PATH"]
    found = shutil.which("yt-dlp", path=path)
    return Path(found) if found else None


# --------------------------------------------------------------------- disk space

#: Bytes per second of audio assumed when sizing a download: 320 kbit/s, above
#: the 256 kbit/s of the best stereo AAC format.
BYTES_PER_SECOND = 40_000
#: A download can hold two copies at once (the Opus source and its m4a).
COPIES = 2
#: Room for the thumbnail, the info.json, and the per-job caches.
HEADROOM_BYTES = 256 * 1024 * 1024
#: Assumed when the duration is not known yet: three hours.
DEFAULT_DURATION_SECONDS = 3 * 3600


def bytes_needed(duration_seconds: float | None) -> int:
    """Free space a download of ``duration_seconds`` needs in its directory."""
    if duration_seconds is None or not math.isfinite(duration_seconds) or duration_seconds <= 0:
        duration_seconds = DEFAULT_DURATION_SECONDS
    return math.ceil(duration_seconds * BYTES_PER_SECOND * COPIES) + HEADROOM_BYTES


def _size(count: int) -> str:
    value = float(count)
    for unit in ("bytes", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "bytes" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")  # pragma: no cover


def check_free_space(
    directory: Path,
    needed: int,
    *,
    usage: Callable[[Path], tuple[int, int, int]] | None = None,
) -> None:
    """Fail early, with the figures, when ``directory`` has less than ``needed`` free (PERF-6)."""
    free = (usage or shutil.disk_usage)(directory)[2]
    if free < needed:
        raise PluginError(
            "youtube.not_enough_space",
            f"the work directory {directory} has {_size(free)} free; "
            f"this download needs about {_size(needed)}",
            hint="Free some space in the work directory, or move it to a larger disk, "
            "then retry the job.",
        )


# --------------------------------------------------------------------- rate limit


class RunLimiter:
    """One plugin instance's yt-dlp runs, within its ``RateLimitPolicy`` (SRC-7).

    ``policy`` is called at each run, so a policy the instance sets after
    construction applies. Every run counts as one request: starts are spaced
    by the larger of ``min_interval_ms`` and ``60 / requests_per_minute``
    seconds. Downloads also take one of ``max_concurrent_downloads`` slots,
    which they hold until their run has ended.
    """

    def __init__(
        self,
        policy: Callable[[], RateLimitPolicy],
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._policy = policy
        self._clock = clock
        self._sleep = sleep
        self._next_start: float | None = None
        self._pace_lock = asyncio.Lock()
        self._slots = asyncio.Condition()
        self._downloads = 0

    @contextlib.asynccontextmanager
    async def run(self, *, download: bool = False) -> AsyncIterator[None]:
        if download:
            async with self._slots:
                await self._slots.wait_for(
                    lambda: self._downloads < self._policy().max_concurrent_downloads
                )
                self._downloads += 1
        try:
            await self._pace()
            yield
        finally:
            if download:
                async with self._slots:
                    self._downloads -= 1
                    self._slots.notify_all()

    async def _pace(self) -> None:
        policy = self._policy()
        interval = max(policy.min_interval_ms / 1000, 60 / policy.requests_per_minute)
        async with self._pace_lock:
            now = self._clock()
            start = now if self._next_start is None else max(now, self._next_start)
            self._next_start = start + interval
            if start > now:
                await self._sleep(start - now)


# --------------------------------------------------------------------- the run


class ProcessGroupStuck(PluginError):
    """yt-dlp's process group survived SIGKILL; its directory must not be touched."""

    def __init__(self, pgid: int) -> None:
        super().__init__(
            "youtube.process_stuck",
            f"yt-dlp's process group {pgid} did not exit after SIGKILL",
            hint="Check the host for stuck yt-dlp or ffmpeg processes, then retry the job.",
        )


@dataclass(frozen=True)
class Entry:
    """One ``[boardtape:entry:<token>]`` line of a listing: a JSON object as text."""

    payload: str


@dataclass
class RunResult:
    returncode: int | None = None
    #: ``ERROR:`` lines from stderr, redacted, the last few.
    errors: deque[str] = field(default_factory=lambda: deque(maxlen=_ERRORS_KEPT))
    #: Lines that say the match filter skipped the item (a live stream, a premiere).
    filtered: bool = False


_FILTERED = re.compile(r"does not pass filter \(.*\), skipping")


class _Protocol(asyncio.subprocess.SubprocessStreamProtocol):
    """The protocol of ``create_subprocess_exec``, and an event for yt-dlp's exit.

    ``Process.wait()`` will not do: on some Python versions (3.12 is one) it
    returns only once every pipe has closed, and a child that inherited stdout
    or stderr (ffmpeg) keeps them open after yt-dlp has gone, so rule 1 would
    wait for that child instead of stopping it. ``process_exited`` is called as
    soon as yt-dlp is reaped, whatever its pipes.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__(limit=_STREAM_LIMIT, loop=loop)
        self.exited = asyncio.Event()

    def process_exited(self) -> None:
        super().process_exited()
        self.exited.set()


class YtDlpRun:
    """One yt-dlp subprocess. Use as ``async with YtDlpRun(...) as run:``.

    ``events()`` yields what stdout says, parsed, with the job's ``markers``:
    ``Progress``, ``FileDone``, ``LogLine`` and :class:`Entry`. Each is also
    handled as the module docstring says (log, progress) before it is yielded.
    Consume it to the end and call :meth:`wait`, or leave the block early to
    stop the run (rule 1).
    """

    def __init__(
        self,
        executable: Path,
        args: Sequence[str],
        *,
        workdir: Path,
        markers: StdoutMarkers,
        ctx: JobContext,
        grace: float = GRACE_SECONDS,
        kill_wait: float = KILL_WAIT_SECONDS,
        environ: dict[str, str] | None = None,
        proxy: SecretStr | None = None,
        secrets: Iterable[str] = (),
    ) -> None:
        self._argv = [str(executable), *args]
        self._proxy = proxy
        self._secrets = tuple(secrets)
        self._workdir = workdir
        self._markers = markers
        self._ctx = ctx
        self._grace = grace
        self._kill_wait = kill_wait
        self._environ = os.environ if environ is None else environ
        self._proc: asyncio.subprocess.Process | None = None
        self._protocol: _Protocol | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stage: Stage | None = None
        self.result = RunResult()

    @property
    def pid(self) -> int:
        assert self._proc is not None, "the run has not started"
        return self._proc.pid

    async def __aenter__(self) -> Self:
        self._workdir.mkdir(mode=0o700, parents=True, exist_ok=True)
        env = subprocess_env(self._workdir, self._environ, proxy=self._proxy)
        try:
            # create_subprocess_exec, with our protocol (see _Protocol).
            loop = asyncio.get_running_loop()
            transport, protocol = await loop.subprocess_exec(
                lambda: _Protocol(loop),
                *self._argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self._workdir,
                env=env,
                start_new_session=True,  # its own session, so its own process group
            )
        except OSError as exc:
            raise PluginError(
                "youtube.ytdlp_missing",
                f"could not run yt-dlp ({self._argv[0]}): {exc.strerror or type(exc).__name__}",
                hint="Boardtape's image bundles yt-dlp; on a bare-metal install, install it.",
            ) from None
        self._protocol = protocol
        self._proc = asyncio.subprocess.Process(transport, protocol, loop)
        self._stderr_task = asyncio.create_task(self._read_stderr())
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            await self._stop()
        finally:
            if self._stderr_task is not None:
                if not self._stderr_task.done():
                    self._stderr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._stderr_task

    async def events(self) -> AsyncIterator[Event | Entry]:
        assert self._proc is not None and self._proc.stdout is not None
        stdout = self._proc.stdout
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        reader = LineReader()
        exited = asyncio.ensure_future(self._exited())
        try:
            while True:
                read = asyncio.ensure_future(stdout.read(_CHUNK))
                try:
                    done, _ = await asyncio.wait({read, exited}, return_when="FIRST_COMPLETED")
                    if read not in done:
                        # yt-dlp has exited, but a child that inherited stdout (ffmpeg)
                        # keeps the pipe open: stop the rest of the group (rule 1).
                        await self._stop()
                    chunk = await read
                finally:
                    read.cancel()
                text = decoder.decode(chunk, final=not chunk)
                lines = reader.feed(text) + ([] if chunk else reader.close())
                for line in lines:
                    event = self._handle(line)
                    if event is not None:
                        yield event
                if not chunk:
                    return
        finally:
            exited.cancel()

    async def wait(self) -> RunResult:
        """Wait for yt-dlp and the rest of its group; the result is in :attr:`result`."""
        assert self._proc is not None
        self.result.returncode = await self._exited()
        await self._stop()
        if self._stderr_task is not None:
            await self._stderr_task
        return self.result

    # ---------------------------------------------------------------- output

    def _handle(self, line: str) -> Event | Entry | None:
        if line.startswith(self._markers.entry):
            return Entry(line[len(self._markers.entry) :])
        event = parse_line(line, self._markers)
        if isinstance(event, Progress):
            self._report(Stage.DOWNLOADING, event)
        elif isinstance(event, LogLine):
            if event.text:
                self._ctx.log.info("yt-dlp: %s", redact(event.text, self._secrets))
            if event.stage is not None and event.stage != self._stage:
                self._report(event.stage, None)
            if _FILTERED.search(event.text):
                self.result.filtered = True
        return event

    def _report(self, stage: Stage, progress: Progress | None) -> None:
        if progress is None:
            self._stage = stage
            self._ctx.progress(None, stage=stage.value)
            return
        self._stage = stage
        self._ctx.progress(
            progress.fraction,
            stage=stage.value,
            done=progress.downloaded_bytes,
            total=progress.total_bytes,
        )

    async def _read_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        stderr = self._proc.stderr
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        reader = LineReader()
        while True:
            chunk = await stderr.read(_CHUNK)
            text = decoder.decode(chunk, final=not chunk)
            for line in reader.feed(text) + ([] if chunk else reader.close()):
                self._stderr_line(line)
            if not chunk:
                return

    def _stderr_line(self, line: str) -> None:
        if not line:
            return
        text = redact(line, self._secrets)
        if line.startswith("ERROR:"):
            self.result.errors.append(text[:_MESSAGE_LIMIT])
            self._ctx.log.error("yt-dlp: %s", text)
        elif line.startswith("WARNING:"):
            self._ctx.log.warning("yt-dlp: %s", text)
        else:
            self._ctx.log.info("yt-dlp: %s", text)
        if _FILTERED.search(line):
            self.result.filtered = True

    # ---------------------------------------------------------------- stopping

    async def _exited(self) -> int:
        """yt-dlp's exit status, as soon as it has been reaped (see :class:`_Protocol`)."""
        assert self._proc is not None and self._protocol is not None
        await self._protocol.exited.wait()
        code = self._proc.returncode
        assert code is not None
        return code

    def _group_alive(self) -> bool:
        assert self._proc is not None
        try:
            os.killpg(self._proc.pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:  # a member we may not signal: still there
            return True
        return True

    def _signal(self, signum: int) -> None:
        assert self._proc is not None
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self._proc.pid, signum)

    async def _wait_group(self, seconds: float) -> bool:
        """True once yt-dlp is reaped and its group is empty, False after ``seconds``."""
        assert self._proc is not None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        try:
            await asyncio.wait_for(self._exited(), seconds)
        except TimeoutError:
            return False
        while self._group_alive():
            if loop.time() >= deadline:
                return False
            await asyncio.sleep(_POLL_SECONDS)
        return True

    async def _stop(self) -> None:
        """Rule 1: return only once no process of the group is left."""
        proc = self._proc
        if proc is None:
            return
        if proc.returncode is not None and not self._group_alive():
            return
        self._signal(signal.SIGTERM)
        try:
            if await self._wait_group(self._grace):
                return
            self._signal(signal.SIGKILL)
            if not await self._wait_group(self._kill_wait):
                raise ProcessGroupStuck(proc.pid)
        except asyncio.CancelledError:
            # Cancelled again while waiting: don't leave the group running.
            self._signal(signal.SIGKILL)
            raise


# --------------------------------------------------------------------- errors

_UNAVAILABLE = re.compile(
    r"video unavailable|this video is (?:not |un)available|private video|"
    r"has been removed|account associated with this video has been terminated|"
    r"is not available in your country|members-only|this live event will begin|"
    r"premieres in|does not exist|this playlist (?:does not exist|is private)|"
    r"the channel does not have",
    re.IGNORECASE,
)
_SIGN_IN = re.compile(r"sign in to confirm|confirm you.re not a bot|age-restricted", re.IGNORECASE)
_RATE_LIMITED = re.compile(r"HTTP Error 429|Too Many Requests", re.IGNORECASE)


def failure(result: RunResult, what: str) -> PluginError:
    """The error for a run that ended without doing ``what``, from what yt-dlp said."""
    last = result.errors[-1] if result.errors else None
    detail = last.removeprefix("ERROR:").strip() if last else None
    status = "no exit status" if result.returncode is None else f"exit status {result.returncode}"
    message = f"yt-dlp could not {what}: {detail or status}"
    message = message[:_MESSAGE_LIMIT]
    joined = "\n".join(result.errors)
    if _UNAVAILABLE.search(joined):
        return PluginError("source.unavailable", message, hint="The video is not available.")
    if _SIGN_IN.search(joined):
        return PluginError(
            "youtube.sign_in_required",
            message,
            hint="YouTube asked yt-dlp to sign in. Check, in Settings, Sources, that the "
            "PO-token sidecar answers, then retry.",
        )
    if _RATE_LIMITED.search(joined):
        return RateLimitedError(message, hint="YouTube is limiting requests; the job will retry.")
    return PluginError(
        "youtube.ytdlp_failed",
        message,
        hint="The job log has yt-dlp's output. If every download fails, yt-dlp may need updating.",
        retryable=True,
    )
