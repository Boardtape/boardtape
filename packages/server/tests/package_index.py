# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A local Python package index for the tests of *Update yt-dlp now* (SRC-8).

``PackageIndex`` serves PEP 691 JSON project pages and the wheels they list,
on 127.0.0.1, and records every path asked for. ``wheel`` builds a wheel from
a few files. ``ytdlp``, ``plugin`` and ``solver`` give the synthetic packages
an update installs: a ``yt_dlp`` whose ``main`` prints its version, a PO-token
plugin with the two modules the self-test imports, and a challenge solver.
Nothing here is the real code of those projects. All data is synthetic.
"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from packaging.utils import canonicalize_name


def wheel(name: str, version: str, files: Mapping[str, str], requires: Iterable[str] = ()) -> bytes:
    """A wheel of ``files`` (path to text), with its METADATA naming ``requires``."""
    dist = f"{name.replace('-', '_')}-{version}.dist-info"
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    metadata += "".join(f"Requires-Dist: {r}\n" for r in requires)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for path, text in files.items():
            archive.writestr(path, text)
        archive.writestr(f"{dist}/METADATA", metadata)
        archive.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\n")
        archive.writestr(f"{dist}/RECORD", "")
    return out.getvalue()


def ytdlp(version: str, *, says: str | None = None, exit_code: int = 0) -> dict[str, str]:
    """A synthetic ``yt_dlp`` package; ``--version`` prints ``says`` (its version by default)."""
    main = f"""\
import json, sys

def main():
    args = sys.argv[1:]
    if "--version" in args:
        print({(says or version)!r})
        raise SystemExit({exit_code})
    print(json.dumps({{"argv": args, "file": __file__}}))
"""
    return {"yt_dlp/__init__.py": main, "yt_dlp/version.py": f"__version__ = {version!r}\n"}


def plugin(*, http_module: bool = True) -> dict[str, str]:
    """A synthetic PO-token plugin; without ``http_module``, one the self-test cannot import."""
    files = {"yt_dlp_plugins/extractor/getpot_bgutil.py": "# synthetic\n"}
    if http_module:
        files["yt_dlp_plugins/extractor/getpot_bgutil_http.py"] = "# synthetic\n"
    return files


def solver() -> dict[str, str]:
    return {"yt_dlp_ejs/__init__.py": "# synthetic\n"}


@dataclass
class _File:
    filename: str
    body: bytes
    sha256: str
    yanked: bool = False
    requires_python: str | None = None


@dataclass
class PackageIndex:
    """A PEP 691 index on 127.0.0.1: ``url`` is its ``/simple/`` address once started."""

    projects: dict[str, list[_File]] = field(default_factory=dict)
    #: Every path asked for, in order.
    requests: list[str] = field(default_factory=list)
    #: Paths answered with a redirect to another host.
    redirects: set[str] = field(default_factory=set)
    #: Each project's file URLs point here instead, when set.
    file_base: str | None = None
    url: str = ""
    _server: ThreadingHTTPServer | None = None

    def add(
        self,
        name: str,
        version: str,
        files: Mapping[str, str],
        requires: Iterable[str] = (),
        *,
        sha256: str | None = None,
        yanked: bool = False,
        tag: str = "py3-none-any",
    ) -> None:
        body = wheel(name, version, files, requires)
        filename = f"{name.replace('-', '_')}-{version}-{tag}.whl"
        digest = sha256 or hashlib.sha256(body).hexdigest()
        project = canonicalize_name(name)
        self.projects.setdefault(project, []).append(_File(filename, body, digest, yanked))

    def page(self, project: str) -> dict[str, Any]:
        base = self.file_base or "../../files/"
        return {
            "meta": {"api-version": "1.1"},
            "name": project,
            "files": [
                {
                    "filename": f.filename,
                    "url": f"{base}{f.filename}",
                    "hashes": {"sha256": f.sha256},
                    "yanked": f.yanked,
                    **({"requires-python": f.requires_python} if f.requires_python else {}),
                }
                for f in self.projects.get(project, [])
            ],
        }

    def files_asked(self) -> list[str]:
        return [p.rsplit("/", 1)[1] for p in self.requests if p.startswith("/files/")]

    def start(self) -> str:
        index = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                index.requests.append(self.path)
                if self.path in index.redirects:
                    self.send_response(302)
                    self.send_header("Location", "https://elsewhere.invalid/")
                    self.end_headers()
                    return
                parts = self.path.strip("/").split("/")
                if len(parts) == 2 and parts[0] == "simple" and parts[1] in index.projects:
                    body = json.dumps(index.page(parts[1])).encode()
                    kind = "application/vnd.pypi.simple.v1+json"
                elif len(parts) == 2 and parts[0] == "simple":
                    self.send_response(404)
                    self.end_headers()
                    return
                elif len(parts) == 2 and parts[0] == "files":
                    found = [
                        f for fs in index.projects.values() for f in fs if f.filename == parts[1]
                    ]
                    if not found:
                        self.send_response(404)
                        self.end_headers()
                        return
                    body, kind = found[0].body, "application/octet-stream"
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return None

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}).start()
        self.url = f"http://127.0.0.1:{self._server.server_port}/simple/"
        return self.url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
