#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Print one version's CHANGELOG.md section, as the notes of its GitHub Release (stdlib only).

Usage: release-notes.py <version> <CHANGELOG.md> [<link base URL>]

The section starts at a level-2 heading naming the version, in any of the
usual forms (``## [0.1.0a1] - 2026-12-04``, ``## [v0.1.0a1]``, ``## 0.1.0a1``,
``## [0.1.0a1](https://...)``), and ends at the next level-2 heading. Link
reference definitions (``[0.1.0a1]: https://...``) are left out. With a base
URL (``https://github.com/<owner>/<repo>/blob/<tag>/``), relative links such as
``docs/releasing.md`` are made absolute, since a release page has no
repository directory to resolve them against.

Fails (exit 1, one line on stderr) when the section is missing or empty, or
when its heading still says "Unreleased" (set ``## [<version>] - YYYY-MM-DD``
before tagging), so release.yml stops before anything is published.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

HEADING = re.compile(r"^##(?!#)\s*(.*?)\s*$")
LINK_DEFINITION = re.compile(r"^\s{0,3}\[[^\]]+\]:\s+\S+")
# [text](target): a target with no scheme, not an anchor and not site-absolute.
RELATIVE_LINK = re.compile(r"(\]\()(?![a-zA-Z][a-zA-Z0-9+.-]*:|#|/)([^)\s]+)(\))")


def heading_version(title: str) -> str | None:
    """The version a level-2 heading's title names, if it names one."""
    m = re.match(r"\[\s*v?([^\]\s]+)\s*\]|v?([0-9][^\s\]\[()]*)", title)
    if not m:
        return None
    return m.group(1) or m.group(2)


def section(changelog: str, version: str) -> tuple[str, str] | None:
    """(heading title, body) of ``version``'s section, or None."""
    want = version.removeprefix("v")
    lines = changelog.splitlines()
    start = None
    for i, line in enumerate(lines):
        m = HEADING.match(line)
        if not m:
            continue
        if start is not None:
            return lines[start], "\n".join(lines[start + 1 : i])
        if heading_version(m.group(1)) == want:
            start = i
    if start is None:
        return None
    return lines[start], "\n".join(lines[start + 1 :])


def notes(changelog: str, version: str, base_url: str = "") -> str:
    found = section(changelog, version)
    if found is None:
        raise SystemExit(
            f"release-notes: CHANGELOG.md has no '## [{version}]' section; add one before tagging"
        )
    heading, body = found
    kept = [line for line in body.splitlines() if not LINK_DEFINITION.match(line)]
    text = "\n".join(kept).strip()
    if not text:
        raise SystemExit(f"release-notes: the CHANGELOG.md section for {version} is empty")
    if "unreleased" in heading.lower():
        raise SystemExit(
            f"release-notes: CHANGELOG.md still says {heading.lstrip('# ')!r}; "
            f"set the release date (## [{version}] - YYYY-MM-DD) before tagging"
        )
    if base_url:
        base = base_url.rstrip("/") + "/"
        text = RELATIVE_LINK.sub(lambda m: f"{m.group(1)}{base}{m.group(2)}{m.group(3)}", text)
    return text + "\n"


def main(argv: list[str]) -> int:
    if len(argv) not in (3, 4):
        sys.exit(__doc__)
    version, path = argv[1], Path(argv[2])
    sys.stdout.write(notes(path.read_text(encoding="utf-8"), version, *argv[3:]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
