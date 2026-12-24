# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The chapter step's memory grows no faster than the documentation says (#432).

ffmpeg's MP4 demuxer and muxer keep an entry for every AAC frame, so the step's
peak grows with a recording's length. ``memory_needed`` is the measured line,
and the README and the troubleshooting page quote it. This check runs the step
in a process of its own on two synthetic recordings, one minute and three
hours long, and fails if the tools it starts need much more for each frame
than the line says: a change to ffmpeg, or to the command, that makes the step
grow faster is caught here.

It compares the growth, not the peak: what ffmpeg needs before it reads a
frame depends on its build. The image's starts at about 16 MiB, Ubuntu
24.04's at 58 to 71 MiB, since it loads many shared libraries.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from boardtape.renditions.mp4_chapters import AAC_FRAME_SAMPLES, MEMORY_PER_FRAME

pytestmark = pytest.mark.ffmpeg

resource = pytest.importorskip("resource")

SAMPLE_RATE = 44100
#: How far above the line each frame may cost before the check fails. The
#: image's ffmpeg measured 131 to 152 bytes a frame and Ubuntu 24.04's about
#: 105; the line is 150. A regression to watch for is larger than this.
MARGIN = 1.25

#: Runs in a fresh interpreter, so the peak is this step's tools' alone:
#: ``RUSAGE_CHILDREN`` is the largest of ffmpeg's and ffprobe's.
STEP = textwrap.dedent(
    """
    import json, resource, sys
    from pathlib import Path
    from boardtape.media.probe import Chapter
    from boardtape.renditions.mp4_chapters import write_chapters

    audio, length = Path(sys.argv[1]), float(sys.argv[2])
    step = length / 30
    chapters = [Chapter(i * step, (i + 1) * step, f"Track {i + 1}") for i in range(30)]
    assert write_chapters(audio, chapters, expected_duration=length,
                          ffmpeg="ffmpeg", ffprobe="ffprobe")
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    print(json.dumps({"peak": peak * (1 if sys.platform == "darwin" else 1024)}))
    """
)


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", *args], check=True)


def _frames(seconds: float) -> int:
    return math.ceil(seconds * SAMPLE_RATE / AAC_FRAME_SAMPLES)


@pytest.fixture(scope="module")
def recordings(tmp_path_factory: pytest.TempPathFactory) -> dict[int, Path]:
    """Synthetic AAC, by length in minutes: one minute of pink noise, and 180 of it joined."""
    d = tmp_path_factory.mktemp("long")
    minute = d / "minute.m4a"
    _ffmpeg(
        "-f", "lavfi", "-i", f"anoisesrc=color=pink:sample_rate={SAMPLE_RATE}:duration=60",
        "-c:a", "aac", "-b:a", "32k", "-f", "ipod", str(minute),
    )  # fmt: skip
    listing = d / "list.txt"
    listing.write_text(f"file '{minute.name}'\n" * 180)
    joined = d / "three-hours.m4a"
    _ffmpeg(
        "-f", "concat", "-safe", "0", "-i", str(listing),
        "-c", "copy", "-f", "ipod", str(joined),
    )  # fmt: skip
    return {1: minute, 180: joined}


def _peak(audio: Path, seconds: float) -> int:
    proc = subprocess.run(
        [sys.executable, "-c", STEP, str(audio), str(seconds)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)["peak"]


def test_the_chapter_step_grows_no_faster_than_documented(recordings: dict[int, Path]):
    short, long = _peak(recordings[1], 60.0), _peak(recordings[180], 180 * 60.0)
    per_frame = (long - short) / (_frames(180 * 60) - _frames(60))
    assert per_frame <= MARGIN * MEMORY_PER_FRAME, (
        f"the chapter step's tools needed {per_frame:.0f} bytes more for each AAC frame "
        f"({short / 2**20:.1f} MiB for a minute, {long / 2**20:.1f} MiB for three hours); "
        f"the documented line is {MEMORY_PER_FRAME} (#432)"
    )
