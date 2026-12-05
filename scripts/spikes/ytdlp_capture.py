# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Phase 0 spike: record a yt-dlp download job's output (ADR-0005, progress parsing).

Runs inside the Boardtape image, on a Docker network where the bgutil sidecar
answers at http://pot:4416. Builds the arguments with ``prepare_download`` and
the environment with ``subprocess_env``, as a download job will, and records
every stdout and stderr line with its time. It can cancel the run (SIGTERM to
the process group, then SIGKILL) to show what a cancelled job leaves behind.

    docker run --rm --network spike-net -v /data \\
      -v "$PWD/scripts/spikes/ytdlp_capture.py:/capture.py:ro" -v "$PWD/out:/out" \\
      ghcr.io/boardtape/boardtape:0.1.0a1 python /capture.py NAME URL \\
      [--cancel SECONDS | --cancel 'after:REGEX' [--delay S]] [--kill-after S] [yt-dlp args...]

Writes ``/out/NAME.jsonl`` (``{"t", "fd", "line"}`` per line) and
``/out/NAME.summary.json`` (exit status, signals sent, files left in the workdir).
This contacts YouTube: run it on a developer machine, never in CI.
"""

from __future__ import annotations

import json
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
    prepare_download,
    subprocess_env,
)


def main(argv: list[str]) -> int:
    name, url, *rest = argv
    cancel: str | None = None
    kill_after = 10.0
    delay = 0.0
    extra: list[str] = []
    args = iter(rest)
    for arg in args:
        if arg == "--cancel":
            cancel = next(args)
        elif arg == "--kill-after":
            kill_after = float(next(args))
        elif arg == "--delay":
            delay = float(next(args))
        else:
            extra.append(arg)

    work = Path("/data/work") / name
    work.mkdir(parents=True, exist_ok=True)
    options = DownloadOptions(pot_base_url=COMPOSE_POT_BASE_URL, extra_args=tuple(extra))
    command = ["yt-dlp", *prepare_download(url, work, options)]
    env = subprocess_env(work, os.environ)
    env["PATH"] = os.environ["PATH"]  # deno and ffmpeg, as in the image

    start = time.monotonic()
    proc = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=work,
        start_new_session=True,
    )
    lines: list[dict[str, object]] = []
    lock = threading.Lock()
    trigger = threading.Event()
    pattern = re.compile(cancel[6:]) if cancel and cancel.startswith("after:") else None

    def pump(stream: IO[str], fd: str) -> None:
        for line in stream:
            line = line.rstrip("\n")
            with lock:
                lines.append({"t": round(time.monotonic() - start, 3), "fd": fd, "line": line})
            if pattern and pattern.search(line):
                trigger.set()

    assert proc.stdout is not None and proc.stderr is not None
    threads = [
        threading.Thread(target=pump, args=(proc.stdout, "out")),
        threading.Thread(target=pump, args=(proc.stderr, "err")),
    ]
    for thread in threads:
        thread.start()
    signals: list[tuple[str, float]] = []
    if cancel:
        if pattern:
            trigger.wait(timeout=600)
            time.sleep(delay)
        else:
            time.sleep(float(cancel))
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            signals.append(("TERM", round(time.monotonic() - start, 3)))
            try:
                proc.wait(timeout=kill_after)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                signals.append(("KILL", round(time.monotonic() - start, 3)))
    returncode = proc.wait()
    for thread in threads:
        thread.join()

    out = Path("/out")
    with open(out / f"{name}.jsonl", "w", encoding="utf-8") as fh:
        for record in lines:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    left = sorted(
        str(path.relative_to(work)) + ("/" if path.is_dir() else f" ({path.stat().st_size})")
        for path in work.rglob("*")
    )
    summary = {
        "name": name,
        "returncode": returncode,
        "signals": signals,
        "elapsed": round(time.monotonic() - start, 2),
        "left": left,
    }
    (out / f"{name}.summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
