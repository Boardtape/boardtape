#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 The Boardtape contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Keep the web UI's copy of the boardtape.org brand in step with the site (stdlib only).

The brand's tokens and fonts are defined by Boardtape/boardtape.org (its DESIGN.md
and public/assets/). The UI keeps a copy in web/src/theme/brand/, pinned to one
commit of the site in web/src/theme/brand/source.json, which records the sha256 of
each upstream file.

    python3 scripts/sync_brand.py                    # check the copy against source.json
    python3 scripts/sync_brand.py --check-site DIR   # also check DIR, the site at the pin
    python3 scripts/sync_brand.py --update DIR       # re-copy from DIR and re-pin

The first form uses no network and runs in CI's lint job. The second runs in CI
after checking out the site at the pinned commit, so together they prove that the
copy is the site's file at that commit. --update takes a clean checkout of the
site (usually ../boardtape.org at origin/main) and records its HEAD.

The only change made in copying is to tokens.css: a licence and provenance header
is added, and the site's root-absolute font URLs become relative ones, because the
UI is served under a path prefix inside Home Assistant (ADR-0023 decision 7).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
BRAND = WEB / "src" / "theme" / "brand"
SOURCE = BRAND / "source.json"
REPOSITORY = "Boardtape/boardtape.org"

# upstream path in the site -> path of the copy, relative to web/
FONTS = [
    "OverusedGroteskRoman-VF.woff2",
    "CommitMono-400-Regular.woff2",
    "CommitMono-700-Regular.woff2",
    "OFL-ATTRIBUTION.txt",
]
FILES = {
    "public/assets/css/tokens.css": "src/theme/brand/site-tokens.css",
    **{f"public/assets/fonts/{name}": f"src/theme/brand/fonts/{name}" for name in FONTS},
    "public/assets/brand/boardtape-mark-ink.svg": "src/theme/brand/boardtape-mark.svg",
    "public/assets/brand/boardtape-tile-cobalt.svg": "public/favicon.svg",
}
TRANSFORMED = "public/assets/css/tokens.css"
UPSTREAM_FONT_URL = 'url("/assets/fonts/'
COPY_FONT_URL = 'url("./fonts/'
HEADER_END = "Do not edit here: change the site, then run scripts/sync_brand.py --update. */\n"


# REUSE-IgnoreStart
def header(commit: str) -> str:
    return (
        "/* SPDX-FileCopyrightText: 2026 Boardtape Contributors */\n"
        "/* SPDX-License-Identifier: MIT */\n"
        f"/* Copied by scripts/sync_brand.py from {REPOSITORY} at {commit},\n"
        f"   {TRANSFORMED}, with relative font URLs.\n"
        f"   {HEADER_END}"
    )


# REUSE-IgnoreEnd


def to_copy(upstream: bytes, commit: str) -> bytes:
    text = upstream.decode("utf-8")
    if COPY_FONT_URL in text:
        raise SystemExit(
            f"{TRANSFORMED}: already contains {COPY_FONT_URL!r}; cannot copy reversibly"
        )
    return (header(commit) + text.replace(UPSTREAM_FONT_URL, COPY_FONT_URL)).encode("utf-8")


def from_copy(copy: bytes) -> bytes | None:
    """The upstream bytes a copy was made from, or None if it has no valid header."""
    text = copy.decode("utf-8")
    end = text.find(HEADER_END)
    if not text.startswith("/* SPDX-FileCopyrightText:") or end < 0:
        return None
    return text[end + len(HEADER_END) :].replace(COPY_FONT_URL, UPSTREAM_FONT_URL).encode("utf-8")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_source() -> dict[str, object]:
    """source.json, with its list of files read into a map of path to sha256."""
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    entries = source.get("files")
    if isinstance(entries, list):
        source["files"] = {
            entry.get("path"): entry.get("sha256") for entry in entries if isinstance(entry, dict)
        }
    return source


def check_copy(source: dict[str, object]) -> list[str]:
    errors: list[str] = []
    files = source.get("files")
    if source.get("repository") != REPOSITORY or not isinstance(files, dict):
        return [
            f"{SOURCE.relative_to(ROOT)}: expected repository {REPOSITORY!r} and a list of files"
        ]
    if set(files) != set(FILES):
        errors.append(f"{SOURCE.relative_to(ROOT)}: files must be exactly {sorted(FILES)}")
    commit = str(source.get("commit", ""))
    for upstream, local in FILES.items():
        path = WEB / local
        if not path.is_file():
            errors.append(f"{path.relative_to(ROOT)}: missing (run --update)")
            continue
        data = path.read_bytes()
        if upstream == TRANSFORMED:
            if f" at {commit},\n" not in data.decode("utf-8", "replace"):
                errors.append(f"{path.relative_to(ROOT)}: header does not name commit {commit}")
            original = from_copy(data)
            if original is None:
                errors.append(f"{path.relative_to(ROOT)}: provenance header missing or changed")
                continue
            data = original
        if sha256(data) != files.get(upstream):
            errors.append(
                f"{path.relative_to(ROOT)}: differs from {REPOSITORY}@{commit[:12]} {upstream}"
            )
    return errors


def check_site(source: dict[str, object], site: Path) -> list[str]:
    errors: list[str] = []
    head = git_head(site)
    if head != source.get("commit"):
        errors.append(f"{site}: checked out at {head}, but the pin is {source.get('commit')}")
    files = source.get("files")
    assert isinstance(files, dict)
    for upstream in FILES:
        path = site / upstream
        if not path.is_file():
            errors.append(f"{REPOSITORY}: {upstream} missing at the pinned commit")
        elif sha256(path.read_bytes()) != files.get(upstream):
            errors.append(f"{REPOSITORY}: {upstream} at the pinned commit differs from source.json")
    return errors


def git_head(site: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(site), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()


def update(site: Path) -> None:
    dirty = subprocess.run(
        ["git", "-C", str(site), "status", "--porcelain"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    if dirty.strip():
        raise SystemExit(
            f"{site}: has uncommitted changes; check out a clean commit of {REPOSITORY}"
        )
    commit = git_head(site)
    hashes: dict[str, str] = {}
    for upstream, local in FILES.items():
        data = (site / upstream).read_bytes()
        hashes[upstream] = sha256(data)
        target = WEB / local
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(to_copy(data, commit) if upstream == TRANSFORMED else data)
    SOURCE.write_text(
        json.dumps(
            {
                "repository": REPOSITORY,
                "commit": commit,
                # One object per file, path and hash apart: a hash beside a
                # name such as "tokens.css" reads as a key to secret scanners.
                "files": [{"path": path, "sha256": digest} for path, digest in hashes.items()],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"copied {len(FILES)} files from {REPOSITORY}@{commit}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--check-site", type=Path, metavar="DIR", help="a checkout of the site at the pin"
    )
    group.add_argument(
        "--update", type=Path, metavar="DIR", help="a clean checkout of the site to copy from"
    )
    args = parser.parse_args()
    if args.update:
        update(args.update)
    source = load_source()
    errors = check_copy(source)
    if args.check_site:
        errors += check_site(source, args.check_site)
    for error in errors:
        print(f"error: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
