# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Turn a ``ytdlp_capture.py`` recording into a test fixture (stdout only).

    python3 scripts/spikes/ytdlp_fixture.py out/a-default.jsonl VIDEO_ID \\
      packages/server/tests/fixtures/ytdlp/single_format.stdout.txt

- keeps stdout, the only stream the parser reads;
- replaces the video ID with ``BTspike0001``, the job's workdir with
  ``/data/work/job/`` and the job's marker token, wherever it appears, with
  ``FIXTURE_TOKEN``;
- keeps every progress line when there are fewer than 60; otherwise the first
  and last five, every ``n // 30``-th in between (an HLS download prints close
  to a thousand) and every ``finished`` one (one per downloaded file);
- refuses a verbose recording (a ``[debug]`` line on either stream): those
  lines carry the full command line, paths and versions; and refuses media
  URLs (``googlevideo``, ``ip=``), which carry the client's IP and tokens.

Titles and channel names are not redacted: record a freely licensed video.
A truncated last line (an interrupted capture) is dropped.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

SYNTHETIC_ID = "BTspike0001"
#: ``tests/test_youtube_progress.py`` parses the fixtures with this token.
FIXTURE_TOKEN = "0" * 32
#: A marker with the job's token (or none: recordings made before tokens).
MARKER = re.compile(r"^\[boardtape:(progress|file)(?::([0-9a-f]{32}))?\] ")
PROGRESS = f"[boardtape:progress:{FIXTURE_TOKEN}] "


def read_records(source: Path) -> list[dict[str, str]]:
    raw = source.read_text(encoding="utf-8").splitlines()
    records = []
    for number, line in enumerate(raw, 1):
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            if number < len(raw):
                raise SystemExit(f"{source}:{number}: not a JSON line") from None
            print(f"{source}: dropped a truncated last line", file=sys.stderr)
    return records


def is_finished(line: str) -> bool:
    try:
        return json.loads(line[len(PROGRESS) :]).get("status") == "finished"
    except (ValueError, AttributeError):
        return False


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        raise SystemExit("usage: ytdlp_fixture.py RECORDING.jsonl VIDEO_ID TARGET")
    source, video_id, target = Path(argv[0]), argv[1], Path(argv[2])
    records = read_records(source)
    if any(r["line"].startswith("[debug]") for r in records):
        raise SystemExit("verbose recording: capture without --verbose for a fixture")
    lines = [r["line"] for r in records if r["fd"] == "out"]
    if any("googlevideo" in line or "ip=" in line for line in lines):
        raise SystemExit("a media URL in the recording: it carries the client's IP and tokens")
    if not any(video_id in line for line in lines):
        raise SystemExit(f"{video_id} is not in the recording: wrong video ID?")
    tokens = {m.group(2) for line in lines if (m := MARKER.match(line)) and m.group(2)}
    for token in tokens:  # wherever a token appears, not only in its marker
        lines = [line.replace(token, FIXTURE_TOKEN) for line in lines]
    lines = [MARKER.sub(rf"[boardtape:\1:{FIXTURE_TOKEN}] ", line) for line in lines]
    lines = [re.sub(r"/data/work/[^/]+/", "/data/work/job/", line) for line in lines]
    lines = [line.replace(video_id, SYNTHETIC_ID) for line in lines]
    progress = [i for i, line in enumerate(lines) if line.startswith(PROGRESS)]
    finished = [i for i in progress if is_finished(lines[i])]
    keep = set(progress[:5] + progress[-5:] + progress[:: max(1, len(progress) // 30)] + finished)
    kept = [line for i, line in enumerate(lines) if i in keep or not line.startswith(PROGRESS)]
    target.write_text("\n".join(kept) + "\n", encoding="utf-8")
    print(f"{target}: {len(lines)} lines, {len(kept)} kept")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
