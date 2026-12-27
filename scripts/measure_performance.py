#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Measure PRD-0001 PERF-3 and PERF-4 on this machine, and print figures to report.

PERF-3: processing a two-hour recording, from finished download to published
files. PERF-4: the memory an idle instance uses. docs/measuring-performance.md
says how a beta tester runs it, and what to report.

It starts a fresh ``boardtape serve`` of its own, on 127.0.0.1 with a temporary
data directory, and never touches another instance. The recording comes from a
stand-in source that it installs in that data directory the way a third-party
plugin is installed (ADR-0015): a generated two-hour AAC file of noise, about
the size of a real one. A synthetic tracklist of 30 timed rows is handed in
first, naming the recording, so that the recording is added with it (PD-5) and
its first publication has chapters and a CUE sheet. Nothing reaches the network.
The files are published into a new folder inside ``--library``, which is removed
afterwards. Run it with the Python that runs Boardtape, so that ``boardtape``
and its SDK are importable: in the image, ``python``; in a checkout,
``uv run python scripts/measure_performance.py``. It needs ``ffmpeg``.

Exit codes: 0 when both figures were measured, whether or not they meet their
targets; 1 when a measurement could not be made; 2 for an invalid invocation.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: PERF-3's target: processing takes under one minute.
PERF3_TARGET_S = 60.0
#: PERF-4's target: an idle instance uses under 300 MiB.
PERF4_TARGET_MIB = 300.0

#: The stand-in source's plugin id, and the module the plugin directory holds.
SOURCE_ID = "measure"
MODULE = "boardtape_measure_source"
RECORDING_ID = "MeasuredSet01"
ITEM_URL = f"https://fake.invalid/item/{RECORDING_ID}"
#: The audio a typical YouTube download gives: AAC, stereo, 44.1 kHz, 128 kb/s.
#: --bitrate changes the bitrate, and so the file's size for the same length.
BITRATE_KBPS = 128
SAMPLE_RATE = 44100
#: The generated audio is one chunk of this many seconds, repeated without re-encoding.
CHUNK_S = 60

#: The pipeline's steps (boardtape.pipeline.core.CHAIN), in order.
DOWNLOAD = "pipeline.download"
PUBLISH = "pipeline.publish"
STEPS = ("pipeline.probe", "pipeline.plan", "pipeline.render", PUBLISH)

#: uvicorn's line once it listens, and the setup token line (boardtape.auth.setup).
LISTENING = re.compile(r"Uvicorn running on (http://127\.0\.0\.1:\d+)")
SETUP_TOKEN = re.compile(r"^Boardtape setup token: ([A-Za-z0-9_-]+)$", re.MULTILINE)

START_TIMEOUT_S = 60.0
STOP_TIMEOUT_S = 20.0
#: How long the jobs may take to be marked finished once the performance is published.
JOBS_TIMEOUT_S = 30.0

#: The stand-in source. It is the SDK's FakeSource serving one recording, whose
#: download copies the generated file into the job's work directory, as a real
#: download leaves its file there. Its values are filled in by format().
PLUGIN = '''\
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stand-in source of scripts/measure_performance.py. All data is synthetic."""

from __future__ import annotations

import asyncio
import datetime as dt
import io
import os
from pathlib import Path
from typing import ClassVar

from PIL import Image
from pydantic import BaseModel, Field

from boardtape_sdk import DownloadedMedia, JobContext, SourceItem
from boardtape_sdk.testing import FakeRecording, FakeSource, FakeSourceConfig

AUDIO = Path({audio!r})
DURATION_MS = {duration_ms!r}
READ_BYTES = 64 * 1024
FLUSH_BYTES = 16 * 1024 * 1024


def _recordings() -> tuple[FakeRecording, ...]:
    return (
        FakeRecording(
            id={recording_id!r},
            title="Synthetic Artist - Measured Set",
            published_at=dt.datetime(2026, 1, 1, 20, 0, tzinfo=dt.UTC),
            duration_ms=DURATION_MS,
        ),
    )


class MeasureConfig(FakeSourceConfig):
    recordings: tuple[FakeRecording, ...] = Field(default_factory=_recordings)
    playlists: dict[str, tuple[str, ...]] = Field(default_factory=dict)


def _download(src: Path, dst: Path) -> None:
    # A real download arrives at the network's pace, which a disk keeps up
    # with, and away from the event loop; a copy at memory speed would leave
    # most of the recording waiting in memory to be written. So it waits for the
    # disk every FLUSH_BYTES. It reads small pieces, because it runs inside the
    # server, where a real download runs in a process of its own: the allocator
    # keeps large buffers, and PERF-4 would count them as the server's memory.
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        waiting = 0
        while chunk := fin.read(READ_BYTES):
            fout.write(chunk)
            waiting += len(chunk)
            if waiting >= FLUSH_BYTES:
                fout.flush()
                os.fsync(fout.fileno())
                waiting = 0
        fout.flush()
        os.fsync(fout.fileno())


class MeasureSource(FakeSource):
    id: ClassVar[str] = {source_id!r}
    config_model: ClassVar[type[BaseModel]] = MeasureConfig

    def __init__(self, config=None, context=None) -> None:
        super().__init__(config or MeasureConfig(), context)

    async def download(self, item: SourceItem, ctx: JobContext) -> DownloadedMedia:
        recording = self._recording(item)
        size = AUDIO.stat().st_size
        ctx.progress(0.0, stage="download", done=0, total=size)
        path = ctx.workdir / f"{{recording.id}}.m4a"
        part = path.with_name(f".{{path.name}}.part")
        await asyncio.to_thread(_download, AUDIO, part)
        part.replace(path)
        thumbnail = ctx.workdir / f"{{recording.id}}.png"
        out = io.BytesIO()
        Image.new("RGB", (1280, 720), (40, 90, 200)).save(out, format="PNG")
        thumbnail.write_bytes(out.getvalue())
        ctx.progress(1.0, stage="download", done=size, total=size)
        return DownloadedMedia(
            path=path,
            format_id="measure-aac",
            codec="aac",
            bitrate_kbps=round(size * 8 / DURATION_MS, 3),
            metadata=self._metadata(recording),
            thumbnail_path=thumbnail,
        )
'''


class MeasurementFailed(Exception):
    """A measurement could not be made; the message says why."""


# ------------------------------------------------------------------ the machine


def _mount_of(path: Path) -> str:
    """The filesystem and device ``path`` is on, from /proc/self/mounts; '' elsewhere."""
    try:
        lines = Path("/proc/self/mounts").read_text().splitlines()
    except OSError:
        return ""
    best: tuple[str, str, str] | None = None
    resolved = str(path.resolve())
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        device, point, kind = parts[0], parts[1].replace("\\040", " "), parts[2]
        inside = resolved == point or resolved.startswith(point.rstrip("/") + "/")
        if inside and (best is None or len(point) > len(best[1])):
            best = (device, point, kind)
    return f"{best[2]} on {best[0]}" if best else ""


def _model() -> str:
    """The machine's model where Linux names it (a Raspberry Pi does), else its CPU."""
    try:
        return Path("/proc/device-tree/model").read_text().strip("\x00\n ")
    except OSError:
        pass
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            key, _, value = line.partition(":")
            if key.strip() in ("model name", "Model", "Hardware"):
                return value.strip()
    except OSError:
        pass
    try:
        out = subprocess.run(
            ["sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True, check=True
        )
        return out.stdout.strip() or platform.machine()
    except (OSError, subprocess.CalledProcessError):
        return platform.machine()


def _memory_total_mib() -> float | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) / 1024
    except OSError:
        pass
    try:
        out = subprocess.run(
            ["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, check=True
        )
        return int(out.stdout) / 2**20
    except (OSError, ValueError, subprocess.CalledProcessError):
        return None


def _rss_kib_by_pid() -> dict[int, tuple[int, int]]:
    """Every process's parent and resident memory in KiB: /proc on Linux, else ``ps``."""
    found: dict[int, tuple[int, int]] = {}
    proc = Path("/proc")
    if (proc / "self" / "status").exists():
        for entry in proc.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                status = (entry / "status").read_text()
            except OSError:
                continue  # it ended
            ppid = rss = 0
            for line in status.splitlines():
                if line.startswith("PPid:"):
                    ppid = int(line.split()[1])
                elif line.startswith("VmRSS:"):
                    rss = int(line.split()[1])
            found[int(entry.name)] = (ppid, rss)
        return found
    out = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,rss="], capture_output=True, text=True, check=True
    )
    for line in out.stdout.splitlines():
        parts = line.split()
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            found[int(parts[0])] = (int(parts[1]), int(parts[2]))
    return found


def memory_mib(pid: int) -> float:
    """The resident memory of ``pid`` and every process under it, in MiB."""
    table = _rss_kib_by_pid()
    if pid not in table:
        raise MeasurementFailed(f"boardtape serve (process {pid}) is not running")
    total, todo = 0, [pid]
    while todo:
        current = todo.pop()
        total += table[current][1]
        todo.extend(p for p, (ppid, _) in table.items() if ppid == current and p != current)
    return total / 1024


# ------------------------------------------------------------------ the audio


def _run(command: list[str], what: str) -> str:
    try:
        out = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise MeasurementFailed(f"{what}: {exc}") from None
    if out.returncode != 0:
        tail = out.stderr.strip().splitlines()[-3:]
        raise MeasurementFailed(f"{what} failed: {' '.join(tail)}")
    return out.stdout


def make_recording(
    folder: Path, minutes: int, ffmpeg: str, ffprobe: str, bitrate_kbps: int = BITRATE_KBPS
) -> tuple[Path, int]:
    """A ``minutes`` long stereo AAC ``.m4a`` of noise in ``folder``, and its duration in ms.

    One minute is encoded and then repeated without re-encoding, which is quick
    even on a small machine. Noise, not silence, so that the file is as large as
    a real recording at the same bitrate.
    """
    chunk = folder / "chunk.m4a"
    _run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
         f"anoisesrc=d={CHUNK_S}:c=pink:r={SAMPLE_RATE}:a=0.2",
         "-ac", "2", "-c:a", "aac", "-b:a", f"{bitrate_kbps}k", str(chunk)],
        "encoding the audio",
    )  # fmt: skip
    listing = folder / "chunks.txt"
    repeats = max(1, round(minutes * 60 / CHUNK_S))
    listing.write_text(f"file '{chunk.name}'\n" * repeats)
    audio = folder / "recording.m4a"
    _run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
         "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(audio)],
        "joining the audio",
    )  # fmt: skip
    chunk.unlink()
    listing.unlink()
    return audio, duration_of(audio, ffprobe)


def duration_of(audio: Path, ffprobe: str) -> int:
    """``audio``'s duration in ms."""
    probed = _run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(audio)],
        "probing the audio",
    )
    return int(float(json.loads(probed)["format"]["duration"]) * 1000)


def tracklist(duration_ms: int, rows: int) -> dict[str, Any]:
    """A synthetic Boardtape export (``boardtape.tracklist/1``) of ``rows`` evenly timed rows."""
    step = duration_ms // 1000 // rows
    return {
        "schema": "boardtape.tracklist/1",
        "media": [{"source": SOURCE_ID, "id": RECORDING_ID, "url": ITEM_URL}],
        "source_url": "https://tracklists.invalid/synthetic/measured-set",
        "set_title": "Synthetic Artist - Measured Set",
        "dj": "Synthetic Artist",
        "extracted_at": "2026-01-01T00:00:00.000Z",
        "tracks": [
            {
                "row": i,
                "number": f"{i + 1:02d}",
                "is_with": False,
                "artist": f"Synthetic Artist {i + 1:02d}",
                "title": f"Synthetic Track {i + 1:02d}",
                "label": None,
                "timestamp": _clock(i * step * 1000),
            }
            for i in range(rows)
        ],
    }


def install_source(data_dir: Path, audio: Path, duration_ms: int) -> None:
    """Put the stand-in source in the data directory's plugin directory (ADR-0015)."""
    plugins = data_dir / "plugins"
    dist = plugins / f"{MODULE}-0.dist-info"
    dist.mkdir(parents=True, mode=0o700)
    (plugins / f"{MODULE}.py").write_text(
        PLUGIN.format(
            audio=str(audio),
            duration_ms=duration_ms,
            recording_id=RECORDING_ID,
            source_id=SOURCE_ID,
        )
    )
    (dist / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {MODULE.replace('_', '-')}\nVersion: 0\n"
    )
    (dist / "entry_points.txt").write_text(
        f"[boardtape.sources]\n{SOURCE_ID} = {MODULE}:MeasureSource\n"
    )


# ------------------------------------------------------------------ the server


@dataclass
class Server:
    """A ``boardtape serve`` of this script's own, and what it has written."""

    process: subprocess.Popen[bytes]
    url: str = ""
    cookies: dict[str, str] = field(default_factory=dict)
    output: list[str] = field(default_factory=list)

    def log(self) -> str:
        return "".join(self.output)

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if self.cookies:
            request.add_header("Cookie", "; ".join(f"{k}={v}" for k, v in self.cookies.items()))
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                status, headers, raw = response.status, response.headers, response.read()
        except urllib.error.HTTPError as exc:
            status, headers, raw = exc.code, exc.headers, exc.read()
        for cookie in headers.get_all("Set-Cookie") or []:
            name, _, rest = cookie.partition("=")
            self.cookies[name.strip()] = rest.split(";", 1)[0]
        text = raw.decode("utf-8", "replace")
        try:
            return status, json.loads(text) if text else None
        except ValueError:
            return status, text

    def expect(self, method: str, path: str, status: int, body: Any = None) -> Any:
        got, answer = self.request(method, path, body)
        if got != status:
            raise MeasurementFailed(f"{method} {path} answered {got}, not {status}: {answer}")
        return answer


def _boardtape_command() -> list[str]:
    beside = Path(sys.executable).with_name("boardtape")
    if beside.exists():
        return [str(beside)]
    found = shutil.which("boardtape")
    if found:
        return [found]
    return [sys.executable, "-m", "boardtape"]


def start_server(data_dir: Path) -> Server:
    """``boardtape serve`` on a free port of 127.0.0.1, configured by nothing but ``data_dir``."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("BOARDTAPE_")}
    env.update(BOARDTAPE__DATA_DIR=str(data_dir), PYTHONUNBUFFERED="1")
    try:
        process = subprocess.Popen(
            [*_boardtape_command(), "serve", "--host", "127.0.0.1", "--port", "0"],
            cwd=data_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
    except OSError as exc:
        raise MeasurementFailed(f"could not start boardtape serve: {exc}") from None
    server = Server(process)

    def read() -> None:
        assert process.stdout is not None
        for line in iter(process.stdout.readline, b""):
            server.output.append(line.decode("utf-8", "replace"))

    threading.Thread(target=read, daemon=True).start()
    deadline = time.monotonic() + START_TIMEOUT_S
    while time.monotonic() < deadline:
        listening = LISTENING.search(server.log())
        if listening:
            server.url = listening.group(1)
            return server
        if process.poll() is not None:
            break
        time.sleep(0.1)
    stop_server(server)
    raise MeasurementFailed(f"boardtape serve did not start:\n{server.log()[-2000:]}")


def stop_server(server: Server) -> None:
    if server.process.poll() is not None:
        return
    server.process.send_signal(signal.SIGTERM)
    try:
        server.process.wait(STOP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        server.process.kill()
        server.process.wait()


def wait_for(what: str, check: Any, timeout_s: float, every_s: float = 0.25) -> Any:
    deadline = time.monotonic() + timeout_s
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() > deadline:
            raise MeasurementFailed(f"timed out after {timeout_s:.0f} s waiting for {what}")
        time.sleep(every_s)


def jobs_of(server: Server, library_id: int) -> list[dict[str, Any]]:
    """Every job of the library, following the list's pages."""
    items: list[dict[str, Any]] = []
    cursor = ""
    while True:
        query = f"?library_id={library_id}&limit=100" + (
            f"&cursor={urllib.parse.quote(cursor)}" if cursor else ""
        )
        page = server.expect("GET", f"/api/v1/jobs{query}", 200)
        items.extend(page["items"])
        cursor = page.get("next_cursor") or ""
        if not cursor:
            return items


def idle_memory(server: Server, settle_s: float, samples: int = 10) -> float:
    """The most memory the instance uses over ``samples`` seconds once no job is queued or running.

    It first waits ``settle_s`` seconds, so that what start-up or the last job
    left behind has settled.
    """

    def idle() -> bool:
        busy = server.expect("GET", "/api/v1/jobs?status=queued&status=running&limit=1", 200)
        return not busy["items"]

    wait_for("the instance to be idle", idle, timeout_s=600, every_s=1)
    time.sleep(settle_s)
    most = 0.0
    for _ in range(samples):
        most = max(most, memory_mib(server.process.pid))
        time.sleep(1)
    return most


def succeeded_steps(jobs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The first job of each kind that succeeded and has finished, by kind."""
    last: dict[str, dict[str, Any]] = {}
    for job in sorted(jobs, key=lambda j: j["id"]):
        if job["status"] == "succeeded" and job["finished_at"]:
            last.setdefault(job["kind"], job)
    return last


def finished_steps(
    server: Server, library_id: int, performance_id: int, timeout_s: float, every_s: float = 0.25
) -> dict[str, dict[str, Any]]:
    """The download's and each step's job, once every one of them has finished.

    The performance shows as published while its publish job is still being
    marked finished, so the jobs are read again until they all have.
    """
    jobs: list[dict[str, Any]] = []

    def finished() -> dict[str, dict[str, Any]] | None:
        nonlocal jobs
        jobs = [j for j in jobs_of(server, library_id) if j["performance_id"] == performance_id]
        last = succeeded_steps(jobs)
        return last if all(k in last for k in (DOWNLOAD, *STEPS)) else None

    try:
        return wait_for("the jobs to finish", finished, timeout_s=timeout_s, every_s=every_s)
    except MeasurementFailed:
        missing = [k for k in (DOWNLOAD, *STEPS) if k not in succeeded_steps(jobs)]
        raise MeasurementFailed(f"no succeeded job for {', '.join(missing)}: {jobs}") from None


def _at(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def _clock(ms: int) -> str:
    seconds = ms // 1000
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


# ------------------------------------------------------------------ the measurement


def measure(args: argparse.Namespace) -> dict[str, Any]:
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise MeasurementFailed("ffmpeg and ffprobe must be on PATH")
    args.library.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="boardtape-measure-", dir=args.work_dir))
    # A folder of its own in --library, so nothing already there is touched.
    stamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    library = args.library / f"boardtape-measure-{stamp}-{secrets.token_hex(3)}"
    library.mkdir()
    data_dir = work / "data"
    data_dir.mkdir(mode=0o700)
    server: Server | None = None
    try:
        if args.recording is not None:
            audio, duration_ms = args.recording, duration_of(args.recording, ffprobe)
            say(f"Using {audio}: {_clock(duration_ms)}, {audio.stat().st_size / 1e6:.1f} MB")
        else:
            say(f"Making a {args.minutes} minute recording at {args.bitrate} kb/s to process...")
            began = time.monotonic()
            audio, duration_ms = make_recording(work, args.minutes, ffmpeg, ffprobe, args.bitrate)
            say(f"  {_clock(duration_ms)}, {audio.stat().st_size / 1e6:.1f} MB, "
                f"in {time.monotonic() - began:.0f} s")  # fmt: skip
        install_source(data_dir, audio, duration_ms)

        say("Starting a Boardtape instance of its own...")
        server = start_server(data_dir)
        token = SETUP_TOKEN.search(server.log())
        if token is None:
            raise MeasurementFailed(f"serve printed no setup token:\n{server.log()[-2000:]}")
        server.expect(
            "POST",
            "/api/v1/setup",
            201,
            {
                "token": token.group(1),
                "username": "measure-admin",
                "password": secrets.token_urlsafe(24),
            },
        )
        version = server.expect("GET", "/api/v1/system/health", 200).get("version", "")

        say(f"Measuring the idle instance's memory ({args.settle:.0f} s, then {args.samples} s)...")
        idle_at_start = idle_memory(server, args.settle, args.samples)

        storage = server.expect(
            "POST",
            "/api/v1/plugins/instances",
            201,
            {"kind": "storage", "plugin": "local", "name": "Measured Sets",
             "config": {"root": str(library)}},
        )  # fmt: skip
        library_row = server.expect(
            "POST",
            "/api/v1/libraries",
            201,
            {"name": "Measured Sets", "storage_instance_id": storage["id"]},
        )
        library_id = library_row["id"]
        server.expect(
            "POST",
            "/api/v1/plugins/instances",
            201,
            {"kind": "source", "plugin": SOURCE_ID, "name": "Measurement source"},
        )

        say("Adding the recording, with its tracklist, and waiting for it to be published...")
        # The tracklist first, naming the recording's address: the import adds the
        # recording (PD-5), and its first publication has the chapters and the
        # CUE sheet, as a set with a tracklist would.
        submitted = server.expect(
            "POST",
            f"/api/v1/libraries/{library_id}/ingest/tracklists",
            202,
            {"data": tracklist(duration_ms, args.chapters), "url": ITEM_URL},
        )
        import_path = f"/api/v1/jobs/{submitted['job']['id']}"

        def imported() -> int | None:
            job = server.expect("GET", import_path, 200)
            if job["status"] in ("failed", "cancelled"):
                raise MeasurementFailed(f"the tracklist import ended {job['status']}: {job}")
            if job["status"] != "succeeded":
                return None
            listed = server.expect("GET", f"/api/v1/performances?library_id={library_id}", 200)
            return listed["items"][0]["id"] if listed["items"] else None

        performance_id = wait_for("the tracklist import", imported, timeout_s=120)

        def published() -> dict[str, Any] | None:
            answer = server.expect("GET", f"/api/v1/performances/{performance_id}", 200)
            if answer["state"] == "needs_attention":
                raise MeasurementFailed(f"the performance needs attention: {answer['attention']}")
            return answer if answer["state"] == "published" else None

        wait_for("the publication", published, timeout_s=args.timeout, every_s=0.5)
        last = finished_steps(server, library_id, performance_id, timeout_s=JOBS_TIMEOUT_S)
        downloaded = _at(last[DOWNLOAD]["finished_at"])
        processing_s = (_at(last[PUBLISH]["finished_at"]) - downloaded).total_seconds()
        steps = {
            kind.removeprefix("pipeline."): (
                _at(last[kind]["finished_at"]) - _at(last[kind]["started_at"])
            ).total_seconds()
            for kind in STEPS
        }
        files = sorted(p for p in library.rglob("*") if p.is_file() and not p.name.startswith("."))

        say(f"Measuring its memory again ({args.settle:.0f} s, then {args.samples} s)...")
        idle_after = idle_memory(server, args.settle, args.samples)
        memory_total = _memory_total_mib()
        return {
            "boardtape": version,
            "python": platform.python_version(),
            "system": f"{platform.system()} {platform.machine()}",
            "machine": _model(),
            "cpus": os.cpu_count(),
            "memory_mib": None if memory_total is None else round(memory_total),
            "library": {"path": str(args.library), "filesystem": _mount_of(library)},
            "work": {"path": str(work), "filesystem": _mount_of(work)},
            "perf3": {
                "recording_ms": duration_ms,
                "recording_bytes": audio.stat().st_size,
                "chapters": args.chapters,
                "processing_s": round(processing_s, 2),
                "steps_s": {k: round(v, 2) for k, v in steps.items()},
                "waiting_s": round(processing_s - sum(steps.values()), 2),
                "published": [str(p.relative_to(library)) for p in files],
                "published_bytes": sum(p.stat().st_size for p in files),
                "target_s": PERF3_TARGET_S,
                "meets_target": processing_s < PERF3_TARGET_S,
            },
            "perf4": {
                "idle_after_start_mib": round(idle_at_start, 1),
                "idle_after_processing_mib": round(idle_after, 1),
                "target_mib": PERF4_TARGET_MIB,
                "meets_target": max(idle_at_start, idle_after) < PERF4_TARGET_MIB,
            },
        }
    except MeasurementFailed:
        if server is not None and args.verbose:
            sys.stderr.write(server.log())
        raise
    finally:
        if server is not None:
            stop_server(server)
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)
            shutil.rmtree(library, ignore_errors=True)
        else:
            say(f"Kept {work} and {library}.")


def report(result: dict[str, Any]) -> str:
    perf3, perf4 = result["perf3"], result["perf4"]
    memory = f", {result['memory_mib'] / 1024:.1f} GiB memory" if result["memory_mib"] else ""

    def where(place: dict[str, str]) -> str:
        return place["path"] + (f" ({place['filesystem']})" if place["filesystem"] else "")

    def verdict(ok: bool) -> str:
        return "meets the target" if ok else "MISSES the target"

    kinds = ", ".join(Path(p).suffix for p in perf3["published"])
    steps = ", ".join(f"{k} {v:.1f} s" for k, v in perf3["steps_s"].items())
    lines = [
        "",
        "Boardtape performance measurement (PRD-0001 PERF-3, PERF-4)",
        f"  Boardtape {result['boardtape']}, Python {result['python']}, {result['system']}",
        f"  Machine: {result['machine']}, {result['cpus']} CPUs{memory}",
        f"  Library: {where(result['library'])}",
        f"  Work directory: {where(result['work'])}",
        "",
        f"PERF-3  Processing a {_clock(perf3['recording_ms'])} recording "
        f"({perf3['recording_bytes'] / 1e6:.0f} MB, {perf3['chapters']} chapters), "
        "from finished download to published files:",
        f"        {perf3['processing_s']:.1f} s; target under {perf3['target_s']:.0f} s: "
        f"{verdict(perf3['meets_target'])}",
        f"        {steps}, waiting between steps {perf3['waiting_s']:.1f} s",
        f"        published {len(perf3['published'])} files, "
        f"{perf3['published_bytes'] / 1e6:.0f} MB: {kinds}",
        "PERF-4  Memory of the idle instance:",
        f"        {perf4['idle_after_start_mib']:.0f} MiB after start, "
        f"{perf4['idle_after_processing_mib']:.0f} MiB after processing; "
        f"target under {perf4['target_mib']:.0f} MiB: {verdict(perf4['meets_target'])}",
        "",
        "Please report everything from 'Boardtape performance measurement' to here.",
    ]
    return "\n".join(lines)


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Measure PRD-0001 PERF-3 and PERF-4 with a Boardtape instance of its own.",
    )
    parser.add_argument(
        "--library",
        type=Path,
        help="A folder on the disk to publish to, such as a USB disk. A new folder is made "
        "inside it and removed afterwards; nothing else there is touched.",
    )
    parser.add_argument(
        "--work-dir",
        type=Path,
        default=None,
        help="Where the instance's data directory and the generated recording go "
        "(default: the system's temporary folder). Removed afterwards.",
    )
    parser.add_argument(
        "--minutes", type=int, default=120, help="The recording's length (default: 120)."
    )
    parser.add_argument(
        "--bitrate",
        type=int,
        default=BITRATE_KBPS,
        help=f"The recording's AAC bitrate in kb/s, 32 to 320 (default: {BITRATE_KBPS}).",
    )
    parser.add_argument(
        "--chapters",
        type=int,
        default=30,
        help="The rows of its tracklist, and so its chapters (default: 30).",
    )
    parser.add_argument(
        "--settle",
        type=float,
        default=30.0,
        help="Seconds to let the instance settle before measuring its memory (default: 30).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=1800.0,
        help="Seconds to wait for the publication (default: 1800).",
    )
    parser.add_argument(
        "--samples",
        type=int,
        default=10,
        help="Seconds over which memory is sampled, once a second; the most is kept (default: 10).",
    )
    parser.add_argument(
        "--recording",
        type=Path,
        default=None,
        help="Process this .m4a, as --make-recording made it, instead of making one.",
    )
    parser.add_argument(
        "--make-recording",
        type=Path,
        default=None,
        metavar="FOLDER",
        help="Only make the recording, as FOLDER/recording.m4a, and stop.",
    )
    parser.add_argument("--json", action="store_true", help="Print the figures as JSON as well.")
    parser.add_argument(
        "--keep", action="store_true", help="Keep the data directory and the published files."
    )
    parser.add_argument(
        "--verbose", action="store_true", help="Print the server's log when a measurement fails."
    )
    args = parser.parse_args(argv)
    if min(args.minutes, args.chapters, args.samples) < 1 or args.settle < 0 or args.timeout <= 0:
        parser.error(
            "--minutes, --chapters and --samples must be at least 1, and --timeout positive"
        )
    if not 32 <= args.bitrate <= 320:
        parser.error("--bitrate must be from 32 to 320 kb/s")
    if args.work_dir is not None and not args.work_dir.is_dir():
        parser.error(f"--work-dir {args.work_dir} is not a folder")
    if args.make_recording is not None:
        return made(args)
    if args.library is None:
        parser.error("--library is required")
    if args.recording is not None and not args.recording.is_file():
        parser.error(f"--recording {args.recording} is not a file")
    try:
        result = measure(args)
    except MeasurementFailed as exc:
        print(f"measure_performance: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 1
    print(report(result))
    if args.json:
        print(json.dumps(result, indent=2))
    return 0


def made(args: argparse.Namespace) -> int:
    """``--make-recording``: make the recording in its folder, and say how large it is."""
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe or not args.make_recording.is_dir():
        print("measure_performance: needs ffmpeg, ffprobe and an existing folder", file=sys.stderr)
        return 1
    try:
        audio, duration_ms = make_recording(
            args.make_recording, args.minutes, ffmpeg, ffprobe, args.bitrate
        )
    except MeasurementFailed as exc:
        print(f"measure_performance: {exc}", file=sys.stderr)
        return 1
    say(f"Made {audio}: {_clock(duration_ms)}, {audio.stat().st_size / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
