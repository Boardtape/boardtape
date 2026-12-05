# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Phase 0 spike: time the rendition path on a 2-hour synthetic set (ADR-0001, arm64).

Runs inside the Boardtape image, so it uses the image's ffmpeg, mutagen and
Pillow:

    docker run --rm --platform linux/arm64 --cpus 4 --memory 2g -v /data \\
      -v "$PWD/scripts/spikes/renditions_bench.py:/bench.py:ro" \\
      ghcr.io/boardtape/boardtape:0.1.0a1 python /bench.py /data/run

Generates a 2-hour 128 kbit/s AAC file (a sine tone), embeds 40 chapters,
checks the duration and the chapters (start, end, title) with ffprobe, writes
them again (a no-op), sets tags, checks the duration and chapters again, and
normalises a 1920x1080 artwork (checking it decodes as a 1080x1080 JPEG). Prints one JSON line
and exits 1 if a check failed. Writing the chapters again is given the probed
chapters, so it times the comparison that makes it a no-op. Run it in a
throwaway container: it leaves the 116 MB set behind.
"""

from __future__ import annotations

import io
import json
import platform
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

from boardtape.media.probe import Chapter, ProbeResult, probe
from boardtape.renditions.artwork import ArtworkPolicy, normalize_artwork
from boardtape.renditions.mp4_chapters import write_chapters
from boardtape.renditions.tags import apply_tags

DURATION_S = 7200
CHAPTERS = 40


def matches(probed: ProbeResult, chapters: list[Chapter]) -> bool:
    """The probed file has the expected duration and chapters (start, end, title)."""
    return (
        abs(probed.duration - DURATION_S) < 1.0
        and len(probed.chapters) == len(chapters)
        and all(
            abs(got.start - want.start) < 0.01
            and abs(got.end - want.end) < 0.01
            and got.title == want.title
            for got, want in zip(probed.chapters, chapters, strict=True)
        )
    )


def timed(results: dict[str, object], key: str, start: float) -> None:
    results[key] = round(time.perf_counter() - start, 3)


def main(argv: list[str]) -> int:
    work = Path(argv[0])
    work.mkdir(parents=True, exist_ok=True)
    audio = work / "set.m4a"
    results: dict[str, object] = {"machine": platform.machine()}

    start = time.perf_counter()
    subprocess.run(
        [
            "ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi",
            "-i", f"sine=frequency=440:sample_rate=44100:duration={DURATION_S}",
            "-ac", "2", "-c:a", "aac", "-b:a", "128k", str(audio),
        ],
        check=True,
    )  # fmt: skip
    timed(results, "generate_s", start)
    results["size_mb"] = round(audio.stat().st_size / 1e6, 1)

    step = DURATION_S / CHAPTERS
    chapters = [
        Chapter(i * step, (i + 1) * step, f"Artist {i + 1} \u2013 Track {i + 1} (Remix) \u2726")
        for i in range(CHAPTERS)
    ]
    start = time.perf_counter()
    results["remux_changed"] = write_chapters(audio, chapters, expected_duration=DURATION_S)
    timed(results, "remux_s", start)

    start = time.perf_counter()
    probed = probe(audio)
    timed(results, "probe_s", start)
    results["duration_s"] = round(probed.duration, 2)
    results["chapters_ok"] = matches(probed, chapters)

    start = time.perf_counter()
    results["remux_again_changed"] = write_chapters(
        audio, chapters, existing=probed.chapters, expected_duration=DURATION_S
    )
    timed(results, "remux_again_s", start)

    tags = {"\xa9ART": "Synthetic Artist", "\xa9nam": "Synthetic Set", "\xa9alb": "Synthetic"}
    start = time.perf_counter()
    results["tags_changed"] = apply_tags(audio, tags)
    timed(results, "tags_s", start)
    results["tags_again_changed"] = apply_tags(audio, tags)
    results["chapters_kept_after_tags"] = matches(probe(audio), chapters)

    image = Image.radial_gradient("L").resize((1920, 1080)).convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    start = time.perf_counter()
    artwork = normalize_artwork(buffer.getvalue(), ArtworkPolicy())
    timed(results, "artwork_s", start)
    results["artwork"] = [artwork.width, artwork.height, len(artwork.data)]
    with Image.open(io.BytesIO(artwork.data)) as decoded:
        decoded.load()  # the JPEG decodes, at the size it claims
        results["artwork_ok"] = (
            decoded.format == "JPEG"
            and decoded.size == (artwork.width, artwork.height) == (1080, 1080)  # square crop
        )

    print(json.dumps(results, ensure_ascii=False))
    ok = (
        results["remux_changed"] is True
        and results["chapters_ok"] is True
        and results["remux_again_changed"] is False
        and results["tags_changed"] is True
        and results["tags_again_changed"] is False
        and results["chapters_kept_after_tags"] is True
        and results["artwork_ok"] is True
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
