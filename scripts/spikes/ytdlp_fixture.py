# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Turn a ``ytdlp_capture.py`` recording into a test fixture (stdout only).

    python3 scripts/spikes/ytdlp_fixture.py out/a-default.jsonl VIDEO_ID \\
      packages/server/tests/fixtures/ytdlp/single_format.stdout.txt

- keeps stdout, the only stream the parser reads;
- replaces the video ID with ``BTspike0001`` and the job's workdir with
  ``/data/work/job/``;
- keeps the first and last five progress lines and about 30 evenly spaced ones
  in between (an HLS download prints close to a thousand);
- refuses ``[debug]`` lines, which carry the full command line and versions.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PROGRESS = "[boardtape:progress] "
SYNTHETIC_ID = "BTspike0001"


def main(argv: list[str]) -> int:
    source, video_id, target = Path(argv[0]), argv[1], Path(argv[2])
    records = [json.loads(line) for line in source.read_text(encoding="utf-8").splitlines()]
    lines = [r["line"] for r in records if r["fd"] == "out"]
    lines = [re.sub(r"/data/work/[^/]+/", "/data/work/job/", line) for line in lines]
    lines = [line.replace(video_id, SYNTHETIC_ID) for line in lines]
    if any(line.startswith("[debug]") for line in lines):
        raise SystemExit("verbose recording: capture without --verbose for a fixture")
    progress = [i for i, line in enumerate(lines) if line.startswith(PROGRESS)]
    keep = set(progress[:5] + progress[-5:] + progress[:: max(1, len(progress) // 30)])
    kept = [line for i, line in enumerate(lines) if i in keep or not line.startswith(PROGRESS)]
    target.write_text("\n".join(kept) + "\n", encoding="utf-8")
    print(f"{target}: {len(lines)} lines, {len(kept)} kept")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
