# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Phase 0 spike: synthetic media for the Music Assistant spike (ADR-0001, issue #14).

Renders published sets with Boardtape's own rendition code, from a synthetic
setlist, and writes the extra files the spike moves into Music Assistant's
library one at a time. Everything is generated: sine tones, made-up names and
an `example.invalid` source address. Run from the repository root:

    uv run python scripts/spikes/music_assistant_media.py OUT_DIR

and copy `OUT_DIR/boardtape-spike-media.tar.gz` into the Home Assistant dev VM.
The archive holds:

- `sets/`: two sets by "Synthetic Performer Delta", 6 minutes and 4 chapters
  each, rendered as Boardtape renders a publication (PRD-0001 PUB-1): chapters
  from `plan_chapters` written by `write_chapters`, tags by `apply_tags` and
  `set_tags_from_setlist`, artwork by `normalize_artwork`, a CUE sheet by
  `render_cue`. Set 005 has a `cover.jpg` sidecar and a CUE sheet; set 006
  has its cover embedded in the file and no sidecars, so the spike can tell
  which of them Music Assistant reads.
- `timing/`: three 30-second files, one album each, to time a sync after
  adding one file.
- `scope/`: two 30-second files, to check that a sync scoped to one library
  folder leaves another alone.

Needs ffmpeg and ffprobe on PATH. Prints the files and their probed chapters.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

from mutagen.mp4 import MP4, MP4Cover
from PIL import Image, ImageDraw

from boardtape.chapters.planner import group_entries, plan_chapters
from boardtape.media.probe import probe
from boardtape.renditions.artwork import normalize_artwork
from boardtape.renditions.cue import CueHeader, render_cue
from boardtape.renditions.mp4_chapters import write_chapters
from boardtape.renditions.tags import ALBUM, ARTIST, DATE, TITLE, apply_tags, set_tags_from_setlist
from boardtape_sdk.models import EntryTime, SetlistEntry, TrackRef

PERFORMER = "Synthetic Performer Delta"
SECTION_S = 90
#: (artist, title, frequency) of each chapter; 4 x 90 s = 6 minutes.
TRACKS = (
    ("Synthetic Artist One", "Opening Tone", 262),
    ("Synthetic Artist Two", "Second Tone (Extended Mix)", 330),
    ("Synthetic Artist Thrée", "Third Tone", 392),
    ("Synthetic Artist Four", "Closing Tone", 523),
)


def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", *args], check=True)


def tone_set(path: Path) -> None:
    """Four 90-second tones, joined, as 128 kbit/s stereo AAC (as a download would be)."""
    inputs: list[str] = []
    for _, _, freq in TRACKS:
        inputs += [
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate=44100:duration={SECTION_S}",
        ]
    joined = (
        "".join(f"[{i}:a]" for i in range(len(TRACKS))) + f"concat=n={len(TRACKS)}:v=0:a=1[out]"
    )
    ffmpeg(
        *inputs,
        "-filter_complex",
        joined,
        "-map",
        "[out]",
        "-ac",
        "2",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        str(path),
    )


def short_tone(path: Path, freq: int) -> None:
    ffmpeg("-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration=30",
           "-ac", "2", "-c:a", "aac", "-b:a", "128k", str(path))  # fmt: skip


def artwork(label: str) -> bytes:
    """A 1280x720 gradient with a label, normalised as Boardtape normalises thumbnails."""
    image = Image.linear_gradient("L").rotate(90).resize((1280, 720)).convert("RGB")
    ImageDraw.Draw(image).text((40, 40), label, fill=(255, 255, 255))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return normalize_artwork(buffer.getvalue()).data


def render_set(root: Path, number: str, *, sidecars: bool) -> Path:
    title = f"Synthetic Set {number}"
    folder = root / "sets" / PERFORMER / f"2026-12-01 - {title}"
    folder.mkdir(parents=True)
    audio = folder / f"{title}.m4a"
    tone_set(audio)

    # The tags a download leaves, then the ones Boardtape sets once a setlist is known.
    apply_tags(audio, {TITLE: f"{PERFORMER} at Synthetic Venue ({title})", DATE: "2026-12-01"})
    set_tags_from_setlist(
        audio,
        performer=PERFORMER,
        title=title,
        youtube_id=f"SYNTH{number}xx",
        source_url=f"https://example.invalid/tracklist/synthetic-{number}",
    )

    entries = [
        SetlistEntry(position=i, number=str(i + 1), track=TrackRef(artist=artist, title=name))
        for i, (artist, name, _) in enumerate(TRACKS)
    ]
    times = [EntryTime(position=i, start_ms=i * SECTION_S * 1000) for i in range(len(TRACKS))]
    duration = probe(audio).duration
    plan = plan_chapters(group_entries(entries, times), duration)
    write_chapters(audio, plan.chapters(), expected_duration=duration)

    cover = artwork(f"{PERFORMER} / {title}")
    if sidecars:
        (folder / "cover.jpg").write_bytes(cover)
        source_url = f"https://example.invalid/tracklist/synthetic-{number}"
        header = CueHeader(performer=PERFORMER, title=title, source_url=source_url)
        (folder / f"{title}.cue").write_text(render_cue(plan, header, audio.name), encoding="utf-8")
    else:
        mp4 = MP4(audio)
        assert mp4.tags is not None
        mp4.tags["covr"] = [MP4Cover(cover, imageformat=MP4Cover.FORMAT_JPEG)]
        mp4.save()
    return audio


def single(root: Path, group: str, artist: str, album: str, freq: int) -> Path:
    folder = root / group / artist / album
    folder.mkdir(parents=True)
    audio = folder / f"01 {album}.m4a"
    short_tone(audio, freq)
    apply_tags(audio, {ARTIST: artist, "aART": artist, ALBUM: album, TITLE: album, DATE: "2026"})
    return audio


def main(argv: list[str]) -> int:
    out = Path(argv[0])
    root = out / "boardtape-spike-media"
    if root.exists():
        print(f"{root} exists; remove it first", file=sys.stderr)
        return 1
    root.mkdir(parents=True)

    files = [render_set(root, "005", sidecars=True), render_set(root, "006", sidecars=False)]
    for i, freq in enumerate((600, 650, 700), start=1):
        files.append(
            single(root, "timing", "Test Artist Epsilon", f"Synthetic Timing {i:02d}", freq)
        )
    files.append(single(root, "scope", "Test Artist Zeta", "Synthetic Scope In", 750))
    files.append(single(root, "scope", "Test Artist Zeta", "Synthetic Scope Out", 800))

    for path in files:
        probed = probe(path)
        print(json.dumps({
            "file": str(path.relative_to(root)),
            "duration_s": round(probed.duration, 2),
            "chapters": [[round(c.start, 3), round(c.end, 3), c.title] for c in probed.chapters],
            "tags": {k: [bytes(v).decode() if isinstance(v, bytes) else str(v) for v in vals]
                     for k, vals in (MP4(path).tags or {}).items() if k != "covr"},
            "embedded_cover": "covr" in (MP4(path).tags or {}),
        }, ensure_ascii=False))  # fmt: skip

    archive = out / "boardtape-spike-media.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(root, arcname="boardtape-spike-media")
    print(f"wrote {archive} ({archive.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
