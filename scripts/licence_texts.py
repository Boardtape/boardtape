#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upstream licence texts in deploy/docker/licenses/ that the image copies.

Deno's binary image and the bgutil plugin's wheel carry no licence text, so this
repository keeps each one. In deploy/docker/Dockerfile a comment above its COPY
names the pinned version's URL and the text's sha256:

    # licence text: https://raw.githubusercontent.com/<repo>/<tag>/<file> sha256:<hex>
    COPY --chmod=644 deploy/docker/licenses/<file> /opt/boardtape/licenses/<dir>/<file>

Renovate bumps the version in the URL with its pin. scripts/check_pins.py checks,
offline, that the version is the pinned one and that the file has that sha256.

    python3 scripts/licence_texts.py --check   # CI, on pull requests: each file is its URL's text
    python3 scripts/licence_texts.py           # writes each text, and its sha256 in the Dockerfile

Both need network access. Stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = "deploy/docker/Dockerfile"
#: Seconds to wait before each further attempt: the site answers 503 now and then.
RETRY_AFTER = (2, 5, 10, 20)

LICENCE_TEXT = re.compile(
    r"^# licence text: (?P<url>https://raw\.githubusercontent\.com/\S+) "
    r"sha256:(?P<sha256>[0-9a-f]{64})\n"
    r"COPY --chmod=644 (?P<path>deploy/docker/licenses/\S+) /opt/boardtape/licenses/\S+$",
    re.M,
)


class LicenceText(NamedTuple):
    url: str
    sha256: str
    path: str


def licence_texts(dockerfile: str) -> list[LicenceText]:
    return [LicenceText(**m.groupdict()) for m in LICENCE_TEXT.finditer(dockerfile)]


def passing(exc: Exception) -> bool:
    """Whether another attempt may do better: not after a 4xx (the version has no
    such file) or a certificate that does not verify."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500
    return not isinstance(getattr(exc, "reason", None), ssl.SSLCertVerificationError)


def fetch(url: str, *, sleep: Callable[[float], None] = time.sleep) -> bytes:
    """The body at ``url``; a server error or a failed connection is tried again."""
    for wait in (*RETRY_AFTER, None):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                return response.read()
        except (OSError, http.client.HTTPException) as exc:
            if wait is None or not passing(exc):
                raise
            print(f"{url}: {exc}; trying again in {wait} s", file=sys.stderr)
            sleep(wait)
    raise AssertionError("unreachable")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check or refresh the upstream licence texts.")
    parser.add_argument("--check", action="store_true", help="change nothing; fail on a difference")
    check = parser.parse_args(argv).check
    dockerfile = (ROOT / DOCKERFILE).read_text(encoding="utf-8")
    texts = licence_texts(dockerfile)
    if not texts:
        print(f"{DOCKERFILE} names no licence text")
        return 1
    differs = False
    for text in texts:
        try:
            upstream = fetch(text.url)
        except (OSError, http.client.HTTPException) as exc:
            print(f"{text.url} cannot be read: {exc}")
            return 1
        path = ROOT / text.path
        if path.is_file() and path.read_bytes() == upstream:
            print(f"{text.path} is the text at {text.url}")
        elif check:
            differs = True
            print(f"{text.path} is not the text at {text.url}; run scripts/licence_texts.py")
        else:
            path.write_bytes(upstream)
            print(f"wrote {text.path} from {text.url}: read what changed before committing it")
        if not check:
            line = f"{text.url} sha256:"
            sha256 = hashlib.sha256(upstream).hexdigest()
            dockerfile = dockerfile.replace(line + text.sha256, line + sha256)
    if not check:
        (ROOT / DOCKERFILE).write_text(dockerfile, encoding="utf-8")
    return 1 if differs else 0


if __name__ == "__main__":
    sys.exit(main())
