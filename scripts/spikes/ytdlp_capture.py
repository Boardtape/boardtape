# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Phase 0 spike: record a yt-dlp download job's output (ADR-0005, progress parsing).

Runs inside the Boardtape image, on a Docker network where the bgutil sidecar
answers at http://pot:4416. Builds the arguments with ``prepare_download`` and
the environment with ``subprocess_env``, as a download job will, and records
every stdout and stderr line with its time. It can cancel the run (SIGTERM to
the process group, then SIGKILL) to show what a cancelled job leaves behind.

    docker run --rm --network spike-net -v /data -v "$PWD/out:/out" \\
      -v "$PWD/scripts/spikes/ytdlp_capture.py:/capture.py:ro" \\
      -v "$PWD/packages/server/src:/src:ro" -e PYTHONPATH=/src \\
      ghcr.io/boardtape/boardtape:0.1.0a1 python /capture.py NAME URL \\
      [--cancel SECONDS | --cancel 'after:REGEX' [--delay S]] [--kill-after S] [--] [yt-dlp args...]

The script's options come right after NAME and URL; the first other argument
(or ``--``) starts yt-dlp's. ``--cancel after:REGEX`` cancels once a stdout or
stderr line matches, ``--delay`` seconds later. ``--kill-after`` (default 10 s)
is how long SIGTERM gets before SIGKILL, and also how long the rest of the
process group gets to exit before it is killed. ``/out`` must be writable by
the image's user (uid 1000).

The source mount gives the script this tree's argument builder
(``StdoutMarkers`` is newer than 0.1.0a1); ``PYTHONPATH`` never reaches yt-dlp,
whose environment comes from ``subprocess_env``.

Writes ``/out/NAME.jsonl`` (``{"t", "fd", "line"}`` per line, as they arrive) and
``/out/NAME.summary.json`` (exit status, signals sent, files left in the workdir).
The workdir is listed only once every process of the group has exited (ffmpeg
may still be finishing a file after yt-dlp exits). NAME is a new directory
under ``/data/work``. This contacts YouTube: run it on a developer machine,
never in CI.
"""

from __future__ import annotations

import errno
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import IO

from boardtape.builtin.source_youtube.argv import (
    COMPOSE_POT_BASE_URL,
    DownloadOptions,
    StdoutMarkers,
    prepare_download,
    subprocess_env,
)


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        raise
    return True


def wait_group(pgid: int, timeout: float, start: float) -> float | None:
    """Seconds since ``start`` when the group was gone, or None after ``timeout``."""
    deadline = time.monotonic() + timeout
    while group_alive(pgid):
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.05)
    return round(time.monotonic() - start, 3)


USAGE = (
    "usage: capture.py NAME URL [--cancel SECONDS | --cancel after:REGEX [--delay S]]"
    " [--kill-after S] [--] [yt-dlp args...]"
)


def kill_group(pgid: int, sig: signal.Signals) -> bool:
    """Signal the whole group; False if it is already gone."""
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return False
    return True


def parse(
    argv: list[str],
) -> tuple[str, str, float | re.Pattern[str] | None, float, float, list[str]]:
    """Script options come first; the first other argument starts yt-dlp's."""
    if len(argv) < 2 or argv[0].startswith("-") or argv[1].startswith("-"):
        raise SystemExit(USAGE)
    name, url, *rest = argv
    if not re.fullmatch(r"[\w.-]+", name) or name.startswith("."):
        raise SystemExit(f"bad NAME: {name!r}")
    cancel: float | re.Pattern[str] | None = None
    kill_after, delay = 10.0, 0.0
    try:
        while rest and rest[0] in ("--cancel", "--kill-after", "--delay"):
            option, value, *rest = rest
            if option == "--cancel":
                cancel = re.compile(value[6:]) if value.startswith("after:") else float(value)
            elif option == "--kill-after":
                kill_after = float(value)
            else:
                delay = float(value)
    except (ValueError, re.error) as exc:
        raise SystemExit(f"{USAGE}\n{exc}") from None
    if rest and rest[0] == "--":
        rest = rest[1:]
    if delay and not isinstance(cancel, re.Pattern):
        raise SystemExit("--delay applies only to --cancel after:REGEX")
    times = [kill_after, delay] + ([cancel] if isinstance(cancel, float) else [])
    if not all(math.isfinite(t) for t in times):
        raise SystemExit("times must be finite numbers")
    if kill_after <= 0 or min(times) < 0:
        raise SystemExit("times must not be negative (and --kill-after above zero)")
    return name, url, cancel, kill_after, delay, rest


def main(argv: list[str]) -> int:
    name, url, cancel, kill_after, delay, extra = parse(argv)
    out = Path("/out")
    work = Path("/data/work") / name
    # Checked before the workdir exists, so a rejected argument leaves nothing behind.
    options = DownloadOptions(pot_base_url=COMPOSE_POT_BASE_URL, extra_args=tuple(extra))
    work.mkdir(parents=True)  # a fresh workdir: nothing to resume
    command = ["yt-dlp", *prepare_download(url, work, options, markers=StdoutMarkers.new())]
    env = subprocess_env(work, os.environ)
    # A SIGTERM to this script (docker stop) unwinds through the finally below,
    # which kills yt-dlp's group instead of leaving it running.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

    lock = threading.Lock()
    trigger = threading.Event()
    pattern = cancel if isinstance(cancel, re.Pattern) else None
    signals: list[tuple[str, float]] = []
    triggered = None
    record_errors: list[str] = []
    proc: subprocess.Popen[str] | None = None
    threads: list[threading.Thread] = []
    # Lines are written as they arrive, so an interrupted run keeps its recording.
    with open(out / f"{name}.jsonl", "w", encoding="utf-8") as record:
        start = time.monotonic()

        def pump(stream: IO[str], fd: str) -> None:
            # Keeps reading whatever happens to the recording: a pump that stopped
            # would leave yt-dlp blocked on a full pipe.
            for line in stream:
                line = line.rstrip("\n")
                entry = {"t": round(time.monotonic() - start, 3), "fd": fd, "line": line}
                with lock:
                    if record.closed:  # gave up waiting for this pump
                        return
                    try:
                        record.write(json.dumps(entry, ensure_ascii=False) + "\n")
                        record.flush()
                    except OSError as exc:  # a full or failing /out
                        if len(record_errors) < 10:
                            record_errors.append(f"{fd}: {exc!r}")
                if pattern and pattern.search(line):
                    trigger.set()

        try:
            proc = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                encoding="utf-8",  # what --encoding utf-8 makes yt-dlp write
                errors="replace",  # an undecodable byte must not stop a pump (and fill the pipe)
                env=env,
                cwd=work,
                start_new_session=True,
            )
            assert proc.stdout is not None and proc.stderr is not None
            threads = [
                threading.Thread(target=pump, args=(proc.stdout, "out"), daemon=True),
                threading.Thread(target=pump, args=(proc.stderr, "err"), daemon=True),
            ]
            for thread in threads:
                thread.start()
            if pattern:
                while proc.poll() is None and not trigger.wait(0.1):
                    pass
                triggered = trigger.is_set()
                time.sleep(delay)
            elif isinstance(cancel, float):
                time.sleep(cancel)
            if cancel is not None and proc.poll() is None:
                if kill_group(proc.pid, signal.SIGTERM):
                    signals.append(("TERM", round(time.monotonic() - start, 3)))
                try:
                    proc.wait(timeout=kill_after)
                except subprocess.TimeoutExpired:
                    if kill_group(proc.pid, signal.SIGKILL):
                        signals.append(("KILL", round(time.monotonic() - start, 3)))
            returncode = proc.wait()
            # The rest of the group (ffmpeg, deno) got the same signal but may still
            # be running; list the workdir only once they are gone. The image's tini
            # (PID 1) reaps orphans; without a reaping PID 1 they stay zombies, the
            # group never empties, and this reports it as not exited.
            group_exited_after = wait_group(proc.pid, kill_after, start)
            if group_exited_after is None:
                if kill_group(proc.pid, signal.SIGKILL):
                    signals.append(("KILL-group", round(time.monotonic() - start, 3)))
                wait_group(proc.pid, 5.0, start)
        finally:
            # On any way out (an exception, SIGTERM, Ctrl-C) nothing is left running.
            if proc is not None and group_alive(proc.pid):
                kill_group(proc.pid, signal.SIGKILL)
            for thread in threads:
                thread.join(timeout=5.0)
            with lock:  # a pump still running stops at its next line
                record.close()

    left = []
    for path in sorted(work.rglob("*")):
        info = path.lstat()  # a dangling symlink has no target to stat
        suffix = "/" if path.is_dir() and not path.is_symlink() else f" ({info.st_size})"
        left.append(str(path.relative_to(work)) + suffix)
    summary = {
        "name": name,
        "returncode": returncode,
        "signals": signals,
        "triggered": triggered,
        "group_exited_after": group_exited_after,
        "record_errors": record_errors,
        "elapsed": round(time.monotonic() - start, 2),
        "left": left,
    }
    (out / f"{name}.summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
