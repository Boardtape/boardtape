# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Turn a ``ytdlp_capture.py`` recording into a test fixture (stdout only).

    python3 scripts/spikes/ytdlp_fixture.py out/a-default.jsonl VIDEO_ID \\
      packages/server/tests/fixtures/ytdlp/single_format.stdout.txt

- keeps stdout, the only stream the parser reads;
- replaces the video ID with ``BTspike0001``, the job's workdir with
  ``/data/work/job/`` and the job's marker token with ``FIXTURE_TOKEN``;
- keeps every progress line when there are fewer than 60; otherwise the first
  and last five and every ``n // 30``-th in between (an HLS download prints
  close to a thousand);
- refuses a verbose recording (a ``[debug]`` line on either stream): those
  lines carry the full command line, paths and versions.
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
MARKER = re.compile(r"^\[boardtape:(progress|file)(?::[0-9a-f]{32})?\] ")
PROGRESS = f"[boardtape:progress:{FIXTURE_TOKEN}] "


def main(argv: list[str]) -> int:
    source, video_id, target = Path(argv[0]), argv[1], Path(argv[2])
    records = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines()]
    if any(r["line"].startswith("[debug]") for r in records):
        raise SystemExit("verbose recording: capture without --verbose for a fixture")
    lines = [r["line"] for r in records if r["fd"] == "out"]
    if not any(video_id in line for line in lines):
        raise SystemExit(f"{video_id} is not in the recording: wrong video ID?")
    lines = [MARKER.sub(rf"[boardtape:\1:{FIXTURE_TOKEN}] ", line) for line in lines]
    lines = [re.sub(r"/data/work/[^/]+/", "/data/work/job/", line) for line in lines]
    lines = [line.replace(video_id, SYNTHETIC_ID) for line in lines]
    progress = [i for i, line in enumerate(lines) if line.startswith(PROGRESS)]
    keep = set(progress[:5] + progress[-5:] + progress[:: max(1, len(progress) // 30)])
    kept = [line for i, line in enumerate(lines) if i in keep or not line.startswith(PROGRESS)]
    target.write_text("\n".join(kept) + "\n", encoding="utf-8")
    print(f"{target}: {len(lines)} lines, {len(kept)} kept")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
