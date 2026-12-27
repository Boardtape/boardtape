# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""scripts/measure_performance.py, which beta testers run for PERF-3 and PERF-4 (7.11).

The script starts a ``boardtape serve`` of its own with the stand-in source it
installs, so the test runs it as a tester would, on a short recording: it must
print both figures, publish the chapters and the CUE sheet, and leave nothing
behind in the library folder it was given. CI runs it on amd64.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tracemalloc
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "measure_performance.py"


@pytest.fixture(scope="module")
def measure() -> ModuleType:
    spec = importlib.util.spec_from_file_location("measure_performance", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("measure_performance", module)
    spec.loader.exec_module(module)
    return module


def _run(*args: str | Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("BOARDTAPE_")}
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, args)],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
        check=False,
    )


@pytest.mark.ffmpeg
def test_it_prints_both_figures_for_a_short_recording(tmp_path: Path) -> None:
    library = tmp_path / "usb"
    library.mkdir()
    (library / "someone else's file.txt").write_text("left alone")
    work = tmp_path / "work"
    work.mkdir()

    run = _run(
        "--library", library, "--work-dir", work, "--minutes", "1", "--chapters", "5",
        "--settle", "0", "--samples", "1", "--json", "--verbose",
    )  # fmt: skip

    assert run.returncode == 0, run.stderr[-4000:]
    out = run.stdout
    assert "PERF-3  Processing a 0:01:00 recording" in out
    assert "PERF-4  Memory of the idle instance:" in out
    result = json.loads(out[out.index("\n{") :])
    perf3, perf4 = result["perf3"], result["perf4"]
    assert 59_000 <= perf3["recording_ms"] <= 61_000
    assert perf3["processing_s"] > 0
    assert set(perf3["steps_s"]) == {"probe", "plan", "render", "publish"}
    # The tracklist gave chapters, so the publication has its CUE sheet (PUB-1).
    assert sorted(Path(p).suffix for p in perf3["published"]) == [".cue", ".jpg", ".m4a"]
    assert perf4["idle_after_start_mib"] > 0
    assert perf4["idle_after_processing_mib"] > 0
    # Its own folder in the library is gone; nothing else there was touched.
    assert sorted(p.name for p in library.iterdir()) == ["someone else's file.txt"]
    assert list(work.iterdir()) == []


@pytest.mark.ffmpeg
def test_a_recording_made_on_its_own_is_processed_and_left_in_place(tmp_path: Path) -> None:
    """CI's PERF-5 check makes the recording outside the memory cap, then processes it."""
    made = tmp_path / "input"
    made.mkdir()
    run = _run("--make-recording", made, "--minutes", "1")
    assert run.returncode == 0, run.stderr[-4000:]
    recording = made / "recording.m4a"
    assert sorted(p.name for p in made.iterdir()) == ["recording.m4a"]
    before = recording.read_bytes()

    library, work = tmp_path / "usb", tmp_path / "work"
    library.mkdir()
    work.mkdir()
    run = _run(
        "--library", library, "--work-dir", work, "--recording", recording, "--chapters", "5",
        "--settle", "0", "--samples", "1",
    )  # fmt: skip
    assert run.returncode == 0, run.stderr[-4000:]
    assert "PERF-3  Processing a 0:01:00 recording" in run.stdout
    assert recording.read_bytes() == before


def test_a_recording_that_is_not_there_is_refused(tmp_path: Path) -> None:
    run = _run("--library", tmp_path, "--recording", tmp_path / "missing.m4a")
    assert run.returncode == 2
    assert "is not a file" in run.stderr


def test_it_needs_a_library(tmp_path: Path) -> None:
    run = _run("--work-dir", tmp_path)
    assert run.returncode == 2
    assert "--library" in run.stderr


@pytest.mark.ffmpeg
def test_the_bitrate_sets_the_recording_s_size_not_its_length(
    measure: ModuleType, tmp_path: Path
) -> None:
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    assert ffmpeg and ffprobe
    # 64 and 192 kb/s: rates both ffmpeg builds deliver on this noise. Ubuntu
    # 24.04's ffmpeg 6.1, which CI's test jobs use, gives 222 kb/s when asked
    # for 256 or 320; the image's ffmpeg 9.1 gives what it is asked for.
    made = {}
    for kbps in (64, 192):
        folder = tmp_path / str(kbps)
        folder.mkdir()
        audio, duration_ms = measure.make_recording(folder, 1, ffmpeg, ffprobe, kbps)
        made[kbps] = (audio.stat().st_size, duration_ms)
    assert abs(made[64][1] - made[192][1]) < 100
    for kbps, (size, duration_ms) in made.items():
        delivered = size * 8 / duration_ms  # bits per ms = kb/s
        assert kbps * 0.97 < delivered < kbps * 1.06, (kbps, delivered)


def test_the_bitrate_is_checked(tmp_path: Path) -> None:
    for kbps in ("16", "512"):
        run = _run("--library", tmp_path, "--bitrate", kbps)
        assert run.returncode == 2
        assert "--bitrate must be from 32 to 320 kb/s" in run.stderr


def test_the_tracklist_is_timed_across_the_recording(measure: ModuleType) -> None:
    document = measure.tracklist(7_200_000, 30)
    assert document["schema"] == "boardtape.tracklist/1"
    assert document["media"] == [
        {"source": measure.SOURCE_ID, "id": measure.RECORDING_ID, "url": measure.ITEM_URL}
    ]
    stamps = [t["timestamp"] for t in document["tracks"]]
    assert stamps[:2] == ["0:00:00", "0:04:00"]
    assert stamps[-1] == "1:56:00"


def test_the_stand_in_download_keeps_little_in_memory(
    measure: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # It runs inside the server, so what it holds counts towards PERF-4; and it
    # waits for the disk as it goes, which CI's PERF-5 check relies on.
    mib = 1024 * 1024
    src, dst = tmp_path / "recording.m4a", tmp_path / "download.part"
    with open(src, "wb") as file:
        for n in range(40):
            file.write(bytes([n]) * mib)
        file.write(b"the end")
    source: dict[str, Any] = {"__name__": measure.MODULE}
    code = measure.PLUGIN.format(
        audio=str(src), duration_ms=1000, recording_id="synthetic", source_id="synthetic"
    )
    exec(compile(code, "stand-in source", "exec"), source)
    synced: list[int] = []
    fsync = os.fsync

    def record(fd: int) -> None:
        fsync(fd)
        synced.append(os.fstat(fd).st_size)

    monkeypatch.setattr(os, "fsync", record)

    tracemalloc.start()
    try:
        source["_download"](src, dst)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert dst.read_bytes() == src.read_bytes()
    assert synced == [16 * mib, 32 * mib, src.stat().st_size]
    assert peak < mib


def test_it_measures_the_memory_of_a_process(measure: ModuleType) -> None:
    assert 1 < measure.memory_mib(os.getpid()) < 4096


def _job(number: int, kind: str, status: str = "succeeded") -> dict:
    finished = f"2026-01-01T20:00:0{number}Z" if status == "succeeded" else None
    return {
        "id": number,
        "kind": kind,
        "status": status,
        "performance_id": 1,
        "started_at": "2026-01-01T20:00:00Z",
        "finished_at": finished,
    }


class _Jobs:
    """A stand-in for the script's server: each read of the jobs gives the next list."""

    def __init__(self, *reads: list[dict]) -> None:
        self.reads = list(reads)

    def expect(self, method: str, path: str, status: int, body: object = None) -> dict:
        assert (method, status) == ("GET", 200) and path.startswith("/api/v1/jobs?library_id=1")
        items = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        return {"items": items, "next_cursor": None}


def test_it_waits_for_the_publish_job_to_be_marked_finished(measure: ModuleType) -> None:
    # The performance shows as published while its publish job is still running.
    kinds = [measure.DOWNLOAD, *measure.STEPS]
    running = [_job(n, k) for n, k in enumerate(kinds[:-1], 1)]
    running.append(_job(len(kinds), measure.PUBLISH, status="running"))
    done = [*running[:-1], _job(len(kinds), measure.PUBLISH)]
    server = _Jobs(running, done)

    last = measure.finished_steps(server, 1, 1, timeout_s=5, every_s=0)

    assert set(last) == set(kinds)
    assert last[measure.PUBLISH]["finished_at"] == done[-1]["finished_at"]
    assert server.reads == [done]


def test_a_step_that_never_finishes_names_it(measure: ModuleType) -> None:
    kinds = [measure.DOWNLOAD, *measure.STEPS]
    jobs = [_job(n, k) for n, k in enumerate(kinds[:-1], 1)]
    jobs.append(_job(len(kinds), measure.PUBLISH, status="running"))

    with pytest.raises(measure.MeasurementFailed, match=r"no succeeded job for pipeline\.publish"):
        measure.finished_steps(_Jobs(jobs), 1, 1, timeout_s=0, every_s=0)
