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
import subprocess
import sys
from pathlib import Path
from types import ModuleType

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


def test_it_needs_a_library(tmp_path: Path) -> None:
    run = _run("--work-dir", tmp_path)
    assert run.returncode == 2
    assert "--library" in run.stderr


def test_the_tracklist_is_timed_across_the_recording(measure: ModuleType) -> None:
    document = measure.tracklist(7_200_000, 30)
    assert document["schema"] == "boardtape.tracklist/1"
    assert document["media"] == [
        {"source": measure.SOURCE_ID, "id": measure.RECORDING_ID, "url": measure.ITEM_URL}
    ]
    stamps = [t["timestamp"] for t in document["tracks"]]
    assert stamps[:2] == ["0:00:00", "0:04:00"]
    assert stamps[-1] == "1:56:00"


def test_it_measures_the_memory_of_a_process(measure: ModuleType) -> None:
    assert 1 < measure.memory_mib(os.getpid()) < 4096
