# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A package index on 127.0.0.1 that offers a stand-in yt-dlp, for S2 (harness/stand-in-ytdlp.ts).

Run with the server's own Python: ``python -I stand_in_ytdlp_index.py``. It
prints ``Package index: <url>`` once it listens, and serves until it is
stopped. *Update yt-dlp now* (SRC-8), pointed here by
``development.package_index``, installs from it:

- ``yt-dlp`` ``STAND_IN_VERSION``, far newer than any real release. Its
  ``main`` is a stand-in that never touches the network. For a preview
  (``--skip-download``) it writes the synthetic recording's ``info.json``; for
  a download it also writes real audio and a real cover, with ffmpeg, and
  prints the job's file marker, as yt-dlp would.
- ``bgutil-ytdlp-pot-provider``, of the bundled plugin's major version, with
  the two modules the self-test imports and nothing in them.

All data is synthetic: no real artist, title or video id.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import io
import json
import sys
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STAND_IN_VERSION = "2099.1.1"

STAND_IN_MAIN = f'''\
"""A stand-in yt-dlp for Boardtape's browser tests. It never touches the network."""

import json, os, re, shutil, subprocess, sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

VERSION = {STAND_IN_VERSION!r}
SECONDS = 12


def value_after(argv, option, prefix=""):
    for index, arg in enumerate(argv[:-1]):
        if arg == option and argv[index + 1].startswith(prefix):
            return argv[index + 1][len(prefix):]
    return None


def ffmpeg(*args):
    program = shutil.which("ffmpeg")
    if program is None:
        sys.exit("ERROR: the stand-in needs ffmpeg on PATH")
    subprocess.run([program, "-nostdin", "-loglevel", "error", "-y", *args], check=True)


def main():
    argv = sys.argv[1:]
    if "--version" in argv:
        print(VERSION)
        return
    url = argv[argv.index("--") + 1]
    video_id = parse_qs(urlsplit(url).query)["v"][0]
    home = Path(value_after(argv, "-P", "home:") or os.getcwd())
    home.mkdir(parents=True, exist_ok=True)
    print(f"[youtube] Extracting URL: {{url}}", flush=True)
    info = {{
        "id": video_id,
        "title": "Synthetic Artist - Sunrise Set",
        "uploader": "Synthetic Channel",
        "channel": "Synthetic Channel",
        "upload_date": "20260404",
        "duration": SECONDS,
        "webpage_url": url,
        "description": "A synthetic recording for Boardtape's browser tests.",
        "live_status": "not_live",
        "format_id": "140",
        "acodec": "mp4a.40.2",
        "abr": 128,
    }}
    path = home / f"{{video_id}}.info.json"
    path.write_text(json.dumps(info), encoding="utf-8")
    print(f"[info] Writing video metadata as JSON to: {{path}}", flush=True)
    if "--skip-download" in argv:
        return
    marker = next(m for a in argv if (m := re.search(r"\\[boardtape:file:[0-9a-f]{{32}}\\] ", a)))
    cover = home / f"{{video_id}}.jpg"
    ffmpeg("-f", "lavfi", "-i", "color=c=0x336699:s=320x180", "-frames:v", "1", str(cover))
    audio = home / f"{{video_id}}.m4a"
    ffmpeg(
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={{SECONDS}}",
        "-c:a", "aac", "-b:a", "128k", str(audio),
    )
    print(f"[download] Destination: {{audio}}", flush=True)
    print(f"{{marker.group(0)}}{{audio}}", flush=True)
'''


def wheel(name: str, version: str, files: dict[str, str]) -> bytes:
    dist = f"{name.replace('-', '_')}-{version}.dist-info"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for path, text in files.items():
            archive.writestr(path, text)
        archive.writestr(
            f"{dist}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        )
        archive.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\n")
        archive.writestr(f"{dist}/RECORD", "")
    return out.getvalue()


def releases() -> dict[str, list[tuple[str, bytes]]]:
    """Each project's files: (filename, wheel)."""
    major = importlib.metadata.version("bgutil-ytdlp-pot-provider").split(".")[0]
    plugin = f"{major}.99.0"
    return {
        "yt-dlp": [
            (
                f"yt_dlp-{STAND_IN_VERSION}-py3-none-any.whl",
                wheel("yt-dlp", STAND_IN_VERSION, {"yt_dlp/__init__.py": STAND_IN_MAIN}),
            )
        ],
        "bgutil-ytdlp-pot-provider": [
            (
                f"bgutil_ytdlp_pot_provider-{plugin}-py3-none-any.whl",
                wheel(
                    "bgutil-ytdlp-pot-provider",
                    plugin,
                    {
                        "yt_dlp_plugins/extractor/getpot_bgutil.py": "# stand-in\n",
                        "yt_dlp_plugins/extractor/getpot_bgutil_http.py": "# stand-in\n",
                    },
                ),
            )
        ],
    }


def main() -> None:
    projects = releases()
    files = {name: body for found in projects.values() for name, body in found}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parts = self.path.strip("/").split("/")
            if len(parts) == 2 and parts[0] == "simple" and parts[1] in projects:
                page = {
                    "meta": {"api-version": "1.1"},
                    "name": parts[1],
                    "files": [
                        {
                            "filename": name,
                            "url": f"../../files/{name}",
                            "hashes": {"sha256": hashlib.sha256(body).hexdigest()},
                        }
                        for name, body in projects[parts[1]]
                    ],
                }
                self.answer(json.dumps(page).encode(), "application/vnd.pypi.simple.v1+json")
            elif len(parts) == 2 and parts[0] == "files" and parts[1] in files:
                self.answer(files[parts[1]], "application/octet-stream")
            else:
                self.send_response(404)
                self.end_headers()

        def answer(self, body: bytes, kind: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            sys.stderr.write(f"package index: {self.path}\n")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    print(f"Package index: http://127.0.0.1:{server.server_port}/simple/", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
