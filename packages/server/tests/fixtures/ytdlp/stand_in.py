# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A stand-in for the ``yt-dlp`` executable that replays the recorded fixtures.

Run as ``python -I stand_in.py RECORD_DIR <yt-dlp arguments>``, through the
launcher ``test_youtube_runner.make_stand_in`` writes. It never touches the
network. It reads the arguments the way yt-dlp would need them (``-P home:``,
the ``--print`` and ``--progress-template`` markers, the URL after ``--``),
appends what it saw (arguments, environment, process ids) to
``RECORD_DIR/runs.jsonl``, and then, depending on the URL:

- a listing (``--flat-playlist``): prints the synthetic entries of
  ``listing.json`` behind the entry marker;
- ``--skip-download``: writes a synthetic ``<id>.info.json``;
- otherwise a download: replays a recorded ``*.stdout.txt`` with the job's
  token, directory and video id in place of the recorded ones, and does on
  disk what each line says (writes the info.json and the thumbnail, grows the
  ``.part`` file, moves the finished files).

The video id picks the scenario (``SCENARIOS``). Every run also prints, on
stderr, a PO token in a media URL and a cookie header, which must never reach
the job log, and every info.json it writes holds cookie values, which must be
scrubbed. All data is synthetic.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

FIXTURES = Path(__file__).resolve().parent
RECORDED_TOKEN = "0" * 32
RECORDED_DIR = "/data/work/job"
RECORDED_ID = "BTspike0001"

POT_TOKEN = "SyntheticPoToken0123456789abcdef"
COOKIE_VALUE = "SyntheticCookieValue42"

#: Video id -> (recorded fixture, what happens after it).
SCENARIOS: dict[str, tuple[str, str]] = {
    "BThlsfrag01": ("hls_fragments", "exit"),
    "BTcanceldl1": ("cancel_during_download", "hang"),
    "BTcancelpp1": ("cancel_during_postprocessing", "hang"),
    "BTstubborn1": ("cancel_during_download", "hang-ignoring-sigterm"),
    "BTstray0001": ("single_format", "exit-leaving-a-child"),
}
DEFAULT_SCENARIO = ("single_format", "exit")

_WROTE_INFO = re.compile(r"Writing video metadata as JSON to: (.+)$")
_WROTE_THUMB = re.compile(r"Writing video thumbnail \S+ to: (.+)$")
_CONVERTED = re.compile(r'^\[ThumbnailsConvertor\] Converting thumbnail "(.+)" to (\w+)$')
_DELETED = re.compile(r"^Deleting original file (.+) \(pass -k to keep\)$")
_DESTINATION = re.compile(r"^\[(?:download|ExtractAudio)\] Destination: (.+)$")
_MOVED = re.compile(r'^\[MoveFiles\] Moving file "(.+)" to "(.+)"$')
_FORMAT = re.compile(r"Downloading 1 format\(s\): (\S+)")
_MARKER = re.compile(r"\[boardtape:(?:file|progress|entry):([0-9a-f]{32})\] ")


def value_after(argv: list[str], option: str, prefix: str = "") -> str | None:
    for index, arg in enumerate(argv[:-1]):
        if arg == option and argv[index + 1].startswith(prefix):
            return argv[index + 1][len(prefix) :]
    return None


def out(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def err(line: str) -> None:
    sys.stderr.write(line + "\n")
    sys.stderr.flush()


def info_document(video_id: str, format_id: str) -> dict[str, object]:
    cookie = f"SID={COOKIE_VALUE}; HSID={COOKIE_VALUE}"
    return {
        "id": video_id,
        "title": "Synthetic Artist - Synthetic Set",
        "uploader": "Synthetic Uploader",
        "channel": "Synthetic Channel",
        "upload_date": "20260101",
        "duration": 600,
        "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
        "description": "A synthetic recording for tests.",
        "chapters": [
            {"start_time": 0, "end_time": 300, "title": "Opening"},
            {"start_time": 300, "end_time": 600, "title": "Closing"},
        ],
        "thumbnails": [
            {"url": f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg", "width": 1280}
        ],
        "format_id": format_id,
        "acodec": "mp4a.40.2",
        "abr": 129.5,
        "cookies": cookie,
        "http_headers": {"Cookie": cookie, "User-Agent": "synthetic"},
        "formats": [{"format_id": format_id, "cookies": cookie}],
    }


def write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def spawn_child(record_dir: Path, *, ignore_sigterm: bool) -> None:
    """A child in the same process group, holding stdout open, like ffmpeg."""
    code = (
        "import signal, time\n"
        + ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if ignore_sigterm else "")
        + "time.sleep(600)\n"
    )
    child = subprocess.Popen([sys.executable, "-I", "-c", code])
    with (record_dir / "children").open("a", encoding="utf-8") as fh:
        fh.write(f"{child.pid}\n")


def hang(record_dir: Path, *, ignore_sigterm: bool) -> None:
    if ignore_sigterm:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    spawn_child(record_dir, ignore_sigterm=ignore_sigterm)
    time.sleep(600)


def replay(name: str, token: str, home: Path, video_id: str) -> None:
    text = (FIXTURES / f"{name}.stdout.txt").read_text(encoding="utf-8")
    format_id = "140"
    current: Path | None = None
    for raw in text.splitlines():
        line = (
            raw.replace(RECORDED_TOKEN, token)
            .replace(RECORDED_DIR, str(home))
            .replace(RECORDED_ID, video_id)
        )
        if match := _FORMAT.search(line):
            format_id = match.group(1)
        if match := _WROTE_INFO.search(line):
            write(Path(match.group(1)), json.dumps(info_document(video_id, format_id)).encode())
        elif match := _WROTE_THUMB.search(line):
            write(Path(match.group(1)), b"RIFF synthetic webp")
        elif match := _CONVERTED.match(line):
            source = Path(match.group(1))
            write(source.with_suffix("." + match.group(2)), b"\xff\xd8\xff synthetic jpeg")
        elif match := _DELETED.match(line):
            Path(match.group(1)).unlink(missing_ok=True)
        elif match := _DESTINATION.match(line):
            current = Path(match.group(1))
            if line.startswith("[ExtractAudio]"):
                write(current, b"truncated")  # the transcode's output, cut short
            else:
                write(current.with_name(current.name + ".part"), b"")
        elif match := _MOVED.match(line):
            os.replace(match.group(1), match.group(2))
        elif current is not None and line.startswith(f"[boardtape:progress:{token}] "):
            data = json.loads(line.split("] ", 1)[1])
            part = current.with_name(current.name + ".part")
            if data.get("status") == "finished":
                write(current, b"\x00\x00\x00\x20ftypM4A synthetic audio " * 64)
                part.unlink(missing_ok=True)
            else:
                write(part, b"\x00" * 16)
        out(line)


def listing(url: str, argv: list[str]) -> int:
    template = value_after(argv, "--print", "video:") or ""
    prefix = template.split("%(", 1)[0]
    out(f"[youtube:tab] Extracting URL: {url}")
    if "PLgone" in url:
        err("ERROR: [youtube:tab] PLgone: The playlist does not exist.")
        return 1
    entries = json.loads((FIXTURES / "listing.json").read_text(encoding="utf-8"))
    out(f"[download] Downloading playlist: Synthetic uploads ({len(entries)} entries)")
    for index, entry in enumerate(entries, 1):
        out(f"[download] Downloading item {index} of {len(entries)}")
        out(prefix + json.dumps(entry))
        if "PLslowlist" in url:
            time.sleep(600)  # a long listing: the caller stops it after the first item
    out("[download] Finished downloading playlist: Synthetic uploads")
    return 0


def main() -> int:
    record_dir = Path(sys.argv[1])
    argv = sys.argv[2:]
    if "--version" in argv:
        out("2026.01.02")
        return 0
    record = {
        "argv": argv,
        "env": dict(os.environ),
        "cwd": os.getcwd(),
        "pid": os.getpid(),
        "pgid": os.getpgid(0),
        "sid": os.getsid(0),
    }
    with (record_dir / "runs.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")

    url = argv[argv.index("--") + 1]
    tokens = {m.group(1) for arg in argv for m in [_MARKER.search(arg)] if m}
    token = tokens.pop() if tokens else RECORDED_TOKEN
    err("WARNING: [youtube] Unknown codec iamf.001.001.Opus")
    err(
        "WARNING: [youtube] Falling back to https://rr1---sn-synthetic.googlevideo.invalid/"
        f"videoplayback?id=1&pot={POT_TOKEN}&ip=0.0.0.0"
    )
    err(f"[debug] Request headers: Cookie: SID={COOKIE_VALUE}")
    # yt-dlp reads the lower-case names; --verbose prints them.
    if proxy := os.environ.get("all_proxy"):  # noqa: SIM112
        err(f"[debug] Proxy map: {{'http': '{proxy}', 'https': '{proxy}'}}")
        # As an error of a library that has decoded the address would name it.
        err(f"ERROR: Cannot connect to proxy {unquote(proxy)}")
    if cookies := value_after(argv, "--cookies"):
        for line in Path(cookies).read_text(encoding="utf-8").splitlines():
            err(f"WARNING: skipping cookie file entry due to invalid length: {line!r}")

    if "--flat-playlist" in argv:
        return listing(url, argv)

    video_id = parse_qs(urlsplit(url).query)["v"][0]
    home = Path(value_after(argv, "-P", "home:") or os.getcwd())
    if video_id.startswith("BTgone"):
        err(f"ERROR: [youtube] {video_id}: Video unavailable. This video has been removed")
        return 1
    if video_id.startswith("BTerror"):
        err("ERROR: unable to download video data: HTTP Error 403: Forbidden")
        return 1
    if "--skip-download" in argv:
        path = home / f"{video_id}.info.json"
        out(f"[youtube] Extracting URL: {url}")
        out(f"[info] Writing video metadata as JSON to: {path}")
        write(path, json.dumps(info_document(video_id, "140")).encode())
        return 0
    if video_id.startswith("BTliveskip"):
        out(f"[youtube] Extracting URL: {url}")
        out(
            "[download] Synthetic live set does not pass filter "
            "(!is_live & live_status!=is_upcoming), skipping .."
        )
        return 0
    if video_id.startswith("BTforged"):
        real = home / f"{video_id}.m4a"
        write(real, b"synthetic audio")
        out(f"[boardtape:file:{'f' * 32}] {real}")  # another token: plain log text
        out(f"[boardtape:file:{token}] {home.parent / 'elsewhere.m4a'}")
        return 0

    name, after = SCENARIOS.get(video_id, DEFAULT_SCENARIO)
    replay(name, token, home, video_id)
    if after == "hang":
        hang(record_dir, ignore_sigterm=False)
    elif after == "hang-ignoring-sigterm":
        hang(record_dir, ignore_sigterm=True)
    elif after == "exit-leaving-a-child":
        spawn_child(record_dir, ignore_sigterm=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
